"""How magrid reaches the frontends: through the user's shared ssh
connection when there is one, through one of its own otherwise."""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from magrid import remote
from magrid.config import Config

SHARED = {"controlmaster": "auto", "controlpath": "/home/u/.ssh/cm-abc", "controlpersist": "14400",
          "proxycommand": 'ssh g5k -W "$(basename %h .g5k):%p"', "hostname": "nancy.g5k"}  # fmt: skip
PLAIN = {"controlmaster": "false", "controlpersist": "no", "hostname": "nancy.g5k"}  # ssh -G omits unset options


class Sharing(unittest.TestCase):
    def test_shared_needs_auto_and_a_path(self):
        self.assertTrue(remote.shares_connections(SHARED))
        self.assertFalse(remote.shares_connections(PLAIN))
        self.assertFalse(remote.shares_connections({"controlmaster": "auto"}))
        self.assertFalse(remote.shares_connections({"controlmaster": "auto", "controlpath": "none"}))
        self.assertFalse(remote.shares_connections({"controlmaster": "yes", "controlpath": "/tmp/x"}))  # not reused automatically

    def test_argv_follows_the_configuration(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}), \
                mock.patch.object(remote, "local_site", return_value=None):
            with mock.patch.object(remote, "ssh_settings", return_value=SHARED) as settings:
                r = remote.Remote(Config())
                argv = r._argv("nancy")
                self.assertEqual(argv[-2:], ["nancy.g5k", "bash -s"])
                self.assertFalse([a for a in argv if a.startswith("Control")], argv)
                r._argv("nancy")
                self.assertEqual(settings.call_count, 1)  # read once per host
            with mock.patch.object(remote, "ssh_settings", return_value=PLAIN):
                argv = remote.Remote(Config())._argv("nancy")
                self.assertIn("ControlMaster=auto", argv)
                self.assertIn("ControlPersist=300", argv)
                self.assertTrue(any(a.startswith(f"ControlPath={tmp}/magrid/") for a in argv), argv)

    @unittest.skipUnless(shutil.which("ssh"), "no ssh here")
    def test_settings_are_read_locally(self):
        s = remote.ssh_settings("nosuchhost.invalid")  # ssh -G: no connection is made
        self.assertEqual(s.get("hostname"), "nosuchhost.invalid")
        self.assertIn("controlmaster", s)


class Gateway(unittest.TestCase):
    def test_forwarding_only_is_fine(self):
        good, text, detail = remote.gateway_check(SHARED, "nancy.g5k")
        self.assertTrue(good)
        self.assertIn("-W", detail)
        good, text, _ = remote.gateway_check({"proxyjump": "access.grid5000.fr"}, "nancy.g5k")
        self.assertTrue(good)
        self.assertIn("ProxyJump", text)

    def test_a_command_on_the_gateway_is_refused(self):
        nc = {"proxycommand": "ssh g5k \"nc -q 0 `basename %h .g5k` %p\""}
        good, text, detail = remote.gateway_check(nc, "nancy.g5k")
        self.assertIs(good, False)
        self.assertIn("2026-10-29", detail)
        self.assertIn("-W", detail)

    def test_unknown_setups_are_only_reported(self):
        self.assertIsNone(remote.gateway_check(PLAIN, "nancy.g5k")[0])  # direct: on a Grid'5000 machine
        self.assertIsNone(remote.gateway_check({"proxycommand": "nc -X connect -x proxy:3128 %h %p"}, "nancy.g5k")[0])


if __name__ == "__main__":
    unittest.main()


class HostKeys(unittest.TestCase):
    """A frontend ssh has never connected to: said in words, and seen beforehand."""

    def test_a_refusal_says_what_to_do(self):
        # 2026-12-02: a booking at toulouse failed on "Host key verification failed." with no word of why.
        # Readings go through one frontend, a job is submitted on its own site's
        text = remote.ssh_failure("toulouse.g5k", "Host key verification failed.\n")
        self.assertIn("ssh has no host key recorded for it", text)
        self.assertTrue(text.endswith("ssh toulouse.g5k true"), text)
        changed = "@@@@@@\n@  WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!  @\n@@@@@@\nHost key verification failed.\n"
        text = remote.ssh_failure("lyon.g5k", changed)
        self.assertIn("is not the one ssh recorded", text)
        self.assertTrue(text.endswith("ssh-keygen -R lyon.g5k"), text)
        other = remote.ssh_failure("lyon.g5k", "x\nConnection timed out\n")
        self.assertEqual(other, "cannot reach lyon.g5k: Connection timed out")
        self.assertEqual(remote.ssh_failure("lyon.g5k", ""), "cannot reach lyon.g5k: ssh failed")

    def test_a_name_ssh_does_not_know(self):
        # what a new user gets before the alias is in ~/.ssh/config: ssh's own words do not say it is one
        unknown = "ssh: Could not resolve hostname grenoble.g5k: Name or service not known\n"
        text = remote.ssh_failure("grenoble.g5k", unknown, "{site}.g5k")
        self.assertIn("ssh does not know that name", text)
        self.assertIn("as {site}.g5k, a name that ~/.ssh/config has to define (README, Reaching the frontends)", text)

    def test_the_error_reaches_the_user(self):
        failed = mock.Mock(returncode=255, stdout="", stderr="Host key verification failed.\n")
        with mock.patch.object(remote, "local_site", return_value=None), \
                mock.patch.object(remote, "ssh_settings", return_value=SHARED), \
                mock.patch.object(remote.subprocess, "run", return_value=failed):
            with self.assertRaises(remote.RemoteError) as raised:
                remote.Remote(Config()).command("toulouse", ["oarsub", "-l", "host=1"])
        self.assertIn("Connect once by hand and accept the key:  ssh toulouse.g5k true", str(raised.exception))

    def test_frontends_never_connected_to_are_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            known = os.path.join(tmp, "known_hosts")
            open(known, "w").close()
            asked = []

            def settings(host):
                return {"hostname": host, "stricthostkeychecking": "ask", "userknownhostsfile": f"{known} {tmp}/absent"}

            def keygen(argv, **kw):
                asked.append(argv)
                found = "# Host nancy.g5k found: line 3\n|1|abc= ssh-ed25519 AAAA\n" if argv[2] == "nancy.g5k" else ""
                return mock.Mock(returncode=0 if found else 1, stdout=found, stderr="")

            run = mock.patch.object(remote.subprocess, "run", side_effect=keygen)
            with mock.patch.object(remote, "ssh_settings", side_effect=settings), run:
                self.assertEqual(remote.unknown_hosts(["nancy.g5k", "toulouse.g5k"]), ["toulouse.g5k"])
            self.assertEqual(asked[0], ["ssh-keygen", "-F", "nancy.g5k", "-f", known])  # only the files that exist
            self.assertEqual(len(asked), 2)
            # a configuration that accepts new keys by itself never has to ask
            lenient = {"hostname": "toulouse.g5k", "stricthostkeychecking": "accept-new", "userknownhostsfile": known}
            run = mock.patch.object(remote.subprocess, "run", side_effect=keygen)
            with mock.patch.object(remote, "ssh_settings", return_value=lenient), run:
                self.assertEqual(remote.unknown_hosts(["toulouse.g5k"]), [])
