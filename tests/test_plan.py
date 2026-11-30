import shlex
import unittest

from magrid import cal, oar, plan
from magrid.plan import PlanError, Want, When, make_plan, parse_want
from tests.helpers import FRI, H, MON, MON2, SAT, TUE, WED, D, T, cfg, my_job, platform, resv

KNOWN = {"yeti", "dahu", "grdix", "roazhon15"}


def book(snap, specs, when=None, **kw):
    wants = [parse_want(s, None, KNOWN) for s in specs.split()]
    return make_plan(snap, kw.pop("cfg", cfg()), wants, when or When(), **kw)


class Wants(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(parse_want("yeti", None, KNOWN), Want("yeti", 1))
        self.assertEqual(parse_want("yeti:3", None, KNOWN), Want("yeti", 3))
        self.assertEqual(parse_want("3xyeti", None, KNOWN), Want("yeti", 3))
        self.assertEqual(parse_want("YETI:max", None, KNOWN), Want("yeti", None))
        self.assertEqual(parse_want("yeti-2", None, KNOWN), Want("yeti", 1, ["yeti-2"]))
        self.assertEqual(parse_want("yeti-2.grenoble.grid5000.fr", None, KNOWN), Want("yeti", 1, ["yeti-2"]))
        for bad in ("nope", "yeti:0", "yeti:x", "yeti-2:3"):
            with self.assertRaises(PlanError):
                parse_want(bad, None, KNOWN)

    def test_merge(self):
        m = plan.merge_wants([Want("yeti", 1, ["yeti-1"]), Want("dahu", 2), Want("yeti", 1, ["yeti-3"]), Want("dahu", 1)])
        self.assertEqual(m, [Want("yeti", 2, ["yeti-1", "yeti-3"]), Want("dahu", 3)])


class Reservations(unittest.TestCase):
    def test_the_weekend_command_is_the_one_typed_by_hand(self):
        pl = book(platform(T(WED, 19, 30)), "yeti", When(slot="weekend"))
        self.assertTrue(pl.ok, pl.problems)
        r = pl.items[0].request
        self.assertEqual(
            r.argv(),
            ["oarsub", "-q", "default", "-t", "deploy", "-t", "exotic", "-t", "destructive", "-r", "2026-10-09 19:00:00",
             "-l", "{cluster='yeti'}/nodes=1,walltime=61:55:00"],
        )
        self.assertEqual(shlex.split(r.shell()), r.argv())
        self.assertFalse(pl.items[0].floating)

    def test_in_the_middle_of_the_weekend(self):
        now = T(SAT, 14, 0, 20)
        pl = book(platform(now), "dahu:2")
        r = pl.items[0].request
        self.assertTrue(pl.items[0].floating)
        self.assertEqual((r.start, r.end), (T(SAT, 14, 2), T(MON2, 8, 55)))
        self.assertEqual(r.argv()[-1], "{cluster='dahu'}/nodes=2,walltime=42:53:00")

    def test_weekend_with_the_clock_change(self):
        now = cal.at(D(2026, 10, 22), 20)  # Thursday before the clocks go back
        pl = book(platform(now), "yeti", When(slot="weekend"))
        self.assertEqual(pl.items[0].request.argv()[-1], "{cluster='yeti'}/nodes=1,walltime=62:55:00")

    def test_as_early_as_possible_takes_the_first_slot_that_works(self):
        now = T(MON, 13, 10)
        busy = resv("bob", T(MON, 9), T(MON, 19), now=now)
        snap = platform(now, yeti={"busy": {i: [busy] for i in range(1, 5)}})
        pl = book(snap, "yeti")
        # bob's jobs end at 19:00:00 sharp: OAR's gap, then the next whole minute
        self.assertEqual((pl.items[0].request.start, pl.items[0].request.end), (T(MON, 19, 2), T(TUE, 8, 55)))

    def test_max_means_free_for_the_whole_window(self):
        now = T(MON, 13, 10)
        other = resv("bob", T(MON, 21), T(TUE, 7), now=now)
        snap = platform(now, dahu={"busy": {i: [other] for i in range(1, 5)}})
        pl = book(snap, "dahu:max", When(slot="tonight"))
        r = pl.items[0].request
        self.assertEqual((r.nodes, r.start, r.end), (2, T(MON, 19), T(TUE, 8, 55)))

    def test_split_and_the_reservation_limit(self):
        snap = platform(T(MON, 13, 10))
        pl = book(snap, "yeti:2", When(slot="tonight"), split=True)
        self.assertEqual([it.request.nodes for it in pl.items], [1, 1])
        pl = book(snap, "yeti:3", When(slot="tonight"), split=True)
        self.assertFalse(pl.items)
        self.assertIn("limit is 2", pl.problems[0])
        pl = book(snap, "yeti:3", When(slot="tonight"))  # one job for the three nodes is one reservation
        self.assertEqual([it.request.nodes for it in pl.items], [3])
        pl = book(snap, "yeti:3", When(slot="now"), split=True)  # starting now: no limit
        self.assertEqual(len(pl.items), 3)

    def test_limit_is_per_site_and_counts_what_is_already_waiting(self):
        now = T(MON, 13, 10)
        waiting = [my_job("grenoble", resv("me", T(MON, 19), T(TUE, 9), now=now)) for _ in range(2)]
        snap = platform(now, jobs=waiting)
        pl = book(snap, "yeti", When(slot="tonight"))
        self.assertIn("already have 2", pl.problems[0])
        pl = book(snap, "yeti dahu")  # as early as possible: now is not limited
        self.assertEqual(len(pl.items), 2)

    def test_two_requests_share_the_daily_quota(self):
        now = T(MON, 13, 10)
        pl = book(platform(now), "yeti-1 yeti-2", When(slot="now"))
        r = pl.items[0].request
        self.assertEqual((r.nodes, r.hosts, r.walltime), (2, ["yeti-1", "yeti-2"], 4 * H))
        self.assertIn("host in ('yeti-1.grenoble.grid5000.fr','yeti-2.grenoble.grid5000.fr')", r.argv()[-1])

    def test_explicit_end_beyond_the_rules_is_refused_or_clipped(self):
        now = T(MON, 13, 10)
        when = When(start=T(MON, 14), until=T(TUE, 8))
        pl = book(platform(now), "dahu", when)
        self.assertFalse(pl.items)
        self.assertIn("would cross 19:00", pl.problems[0])
        self.assertIn("--clip", pl.problems[0])
        pl = book(platform(now), "dahu", When(start=T(MON, 14), until=T(TUE, 8)), clip=True)
        self.assertEqual(pl.items[0].request.end, T(MON, 18, 55))
        self.assertTrue(pl.notes)

    def test_explicit_window(self):
        now = T(MON, 13, 10)
        pl = book(platform(now), "yeti", When(start=T(MON, 14), duration=3 * H))
        r = pl.items[0].request
        self.assertEqual((r.start, r.walltime), (T(MON, 14), 3 * H))
        pl = book(platform(now), "yeti", When(start=T(TUE, 9), until=T(TUE, 18, 55)))
        self.assertIn("8 are left", pl.problems[0])

    def test_named_node_that_is_busy(self):
        now = T(MON, 13, 10)
        busy = resv("bob", T(MON, 9), T(TUE, 9), now=now)
        snap = platform(now, yeti={"busy": {2: [busy]}})
        pl = book(snap, "yeti-2", When(slot="tonight"))
        self.assertFalse(pl.items)
        self.assertIn("no node is free", pl.problems[0])

    def test_short_stays_in_the_period(self):
        now = T(MON, 17, 30)
        self.assertEqual(book(platform(now), "yeti").items[0].request.end, T(TUE, 8, 55))
        self.assertEqual(book(platform(now), "yeti", When(short=True)).items[0].request.end, T(MON, 18, 55))

    def test_types_can_be_configured(self):
        pl = book(platform(T(MON, 13, 10)), "dahu yeti", cfg=cfg(types=["deploy"]))
        self.assertEqual([it.request.types for it in pl.items], [["deploy"], ["deploy", "exotic"]])


class ExtensionReach(unittest.TestCase):
    """How far a running job can be extended: the rules, and what follows on its node."""

    QUOTA_USED = {"yeti": {MON: (7 * H + 59 * 60) * 64}}  # the day's eight node-hours, taken by this very job

    def snap(self, now, end, follower="me", used=None, extensions=()):
        mine = resv("me", T(MON, 9, 3), end, now=now, job_id=101, submitted=T(MON, 8))
        busy = [mine]
        jobs = [my_job("grenoble", mine, ["yeti-2"], {"yeti": 64})]
        jobs[0].extensions = list(extensions)
        if follower:
            nxt = resv(follower, T(MON, 19), T(TUE, 8, 55), state="waiting", job_id=102, submitted=T(MON, 8))
            busy.append(nxt)
            if follower == "me":
                jobs.append(my_job("grenoble", nxt, ["yeti-2"], {"yeti": 64}))
        s = platform(now, yeti={"busy": {2: busy}}, jobs=jobs, used=self.QUOTA_USED if used is None else used)
        return s, jobs[0]

    def test_the_hour_that_is_not_counted_fits_before_the_next_job(self):
        s, job = self.snap(T(MON, 16, 55), T(MON, 17, 2))
        self.assertEqual(plan.next_on_nodes(s, job)[1].job_id, 102)
        self.assertEqual(plan.extension_reach(s, job, 300), (T(MON, 18, 2), ""))

    def test_no_further_than_the_job_that_follows(self):
        # 2026-11-30: a yeti job extended at 17:00 by its uncounted hour was then said to be extendable until the
        # next morning, with the user's own reservation on the node at 19:00 and the day's quota used up
        s, job = self.snap(T(MON, 17, 3), T(MON, 18, 2), extensions=[(T(MON, 17, 0, 5), H)])
        end, why = plan.extension_reach(s, job, 300)
        self.assertIsNone(end)
        self.assertTrue(why.startswith("its node is taken from 19:00 by your job 102, and before that: "), why)
        s, job = self.snap(T(MON, 17, 3), T(MON, 18, 2), follower="bob", extensions=[(T(MON, 17, 0, 5), H)])
        self.assertTrue(plan.extension_reach(s, job, 300)[1].startswith("its node is taken from 19:00 by bob"))
        # with quota left, the stretch up to the next job can be had
        s, job = self.snap(T(MON, 17, 3), T(MON, 18, 2), used={"yeti": {MON: 2 * H * 64}})
        self.assertEqual(plan.extension_reach(s, job, 300), (T(MON, 18, 58), ""))

    def test_through_the_night_when_nothing_follows(self):
        s, job = self.snap(T(MON, 17, 3), T(MON, 18, 2), follower="", extensions=[(T(MON, 17, 0, 5), H)])
        self.assertIsNone(plan.next_on_nodes(s, job))
        self.assertEqual(plan.extension_reach(s, job, 300), (T(TUE, 8, 55), ""))


class Refusals(unittest.TestCase):
    """A request that cannot be met says why at the times asked, and when the nodes can be had."""

    def setUp(self):
        # 2026-11-28, paradoxe on a Saturday morning: every node held for the weekend until Monday morning. Twenty
        # nodes asked "from now until 18:55" were answered by "no window ... within the rules", without a reason
        self.now = T(SAT, 9, 26)
        self.weekend = resv("aseverin", T(FRI, 19), T(MON2, 8), now=self.now)

    def held(self, nodes):
        return platform(self.now, dahu={"busy": {i: [self.weekend] for i in nodes}})

    def test_nothing_free_at_the_times_asked(self):
        pl = book(self.held(range(1, 7)), "dahu:4", When(slot="now", until=T(SAT, 18, 55)))
        self.assertFalse(pl.items)
        self.assertEqual(pl.problems, ["dahu: no node is free from now until 18:55 (the first one frees up Mon 08:02). "
                                       "4 nodes can be had Mon 08:02 to 08:55 (53min) · Mon 09:00 to 12:00 (3h)"])  # fmt: skip

    def test_too_few_free_at_the_times_asked(self):
        pl = book(self.held(range(1, 5)), "dahu:4", When(slot="now", until=T(SAT, 18, 55)))
        self.assertEqual(pl.problems, ["dahu: only 2 nodes free from now until 18:55, 4 asked. "
                                       "4 nodes can be had Mon 08:02 to 08:55 (53min) · Mon 09:00 to 12:00 (3h)"])  # fmt: skip
        # more than the cluster has: nothing to point to
        pl = book(self.held(range(1, 7)), "dahu:7", When(start=T(MON2, 9), duration=2 * H))
        self.assertEqual(pl.problems, ["dahu: only 6 nodes free from Mon 09:00 until 11:00, 7 asked"])

    def test_a_slot_without_times_keeps_its_wording(self):
        pl = book(self.held(range(1, 7)), "dahu:7", When(slot="now"))
        self.assertEqual(pl.problems, ["dahu: only 6 nodes free in that slot, 7 asked"])


class Queued(unittest.TestCase):
    def test_abaca(self):
        pl = book(platform(T(MON, 13, 10)), "grdix:2")
        self.assertEqual(len(pl.items), 2)  # one job per node, so that each starts as soon as it can
        r = pl.items[0].request
        self.assertEqual(r.argv(), ["oarsub", "-q", "abaca", "-t", "deploy", "-p", "cluster='grdix'", "-l",
                                    "host=1,walltime=48:00:00", "sleep infinity"])
        self.assertEqual(shlex.split(r.shell()), r.argv())
        pl = book(platform(T(MON, 13, 10)), "grdix:2", split=False)
        self.assertEqual(pl.items[0].request.argv()[-2], "host=2,walltime=48:00:00")

    def test_duration(self):
        pl = book(platform(T(MON, 13, 10)), "grdix", When(duration=10 * H))
        self.assertEqual(pl.items[0].request.walltime, 10 * H)
        pl = book(platform(T(MON, 13, 10)), "grdix", When(duration=100 * H))
        self.assertEqual(pl.items[0].request.walltime, 48 * H)
        self.assertTrue(pl.notes)

    def test_besteffort_only(self):
        pl = book(platform(T(MON, 13, 10)), "roazhon15")
        self.assertEqual(pl.items[0].request.argv(), ["oarsub", "-q", "besteffort", "-t", "deploy", "-p", "cluster='roazhon15'",
                                                      "-l", "host=1,walltime=48:00:00", "sleep infinity"])

    def test_besteffort_on_a_default_cluster(self):
        pl = book(platform(T(MON, 13, 10)), "yeti", besteffort=True)
        r = pl.items[0].request
        self.assertEqual((r.queue, r.types, r.is_reservation), ("besteffort", ["deploy", "exotic"], False))

    def test_a_slot_makes_no_sense_for_a_queue(self):
        pl = book(platform(T(MON, 13, 10)), "grdix", When(slot="weekend"))
        self.assertTrue(pl.items)
        self.assertIn("queued, not reserved", pl.notes[0])


class Finalize(unittest.TestCase):
    def test_now_is_set_again_at_submission(self):
        now = T(MON, 13, 10)
        snap = platform(now)
        it = book(snap, "yeti").items[0]
        end = it.request.end
        self.assertIsNone(plan.finalize(it, snap, now + 200))
        self.assertEqual((it.request.start, it.request.end), (T(MON, 13, 15), end))

    def test_the_rules_are_checked_at_the_second_of_submission(self):
        # Planned at 16:59 until 18:55, confirmed after 17:00: still fine, same end.
        snap = platform(T(MON, 16, 59))
        it = book(snap, "yeti").items[0]
        self.assertEqual(it.request.end, T(MON, 18, 55))
        self.assertIsNone(plan.finalize(it, snap, T(MON, 17, 1)))
        # A reservation planned for tonight, confirmed after it has started.
        snap = platform(T(MON, 18, 50))
        it = book(snap, "yeti", When(slot="tonight")).items[0]
        self.assertIn("has passed", plan.finalize(it, snap, T(MON, 19, 0, 5)))

    def test_window_closed(self):
        snap = platform(T(MON, 18, 20))
        it = book(snap, "yeti", When(slot="now", short=True)).items[0]
        self.assertIn("closed", plan.finalize(it, snap, T(MON, 18, 45)))


class Quoting(unittest.TestCase):
    def test_pretty_quote_round_trips(self):
        for arg in ["plain", "2026-10-05 19:00:00", "{cluster='yeti'}/nodes=2,walltime=1:00:00", "it's", 'say "hi"', "$HOME", "a b"]:
            self.assertEqual(shlex.split(oar.pretty_quote(arg)), [arg], arg)


if __name__ == "__main__":
    unittest.main()


class ClockGuard(unittest.TestCase):
    def test_a_job_that_needs_1700_is_not_sent_in_the_first_seconds_after_it(self):
        snap = platform(T(MON, 17, 0, 1))
        it = book(snap, "yeti").items[0]
        self.assertEqual(it.request.end, T(TUE, 8, 55))
        self.assertIn("try again in a few seconds", plan.finalize(it, snap, T(MON, 17, 0, 2)))
        self.assertIsNone(plan.finalize(it, snap, T(MON, 17, 0, 6)))


class FirstSlot(unittest.TestCase):
    """A production cluster under an admin reservation from 08:00. Node 1 is idle
    until then, node 2 comes back from a job at 22:00, and a full-length job
    only starts after the reservation."""

    def setUp(self):
        from tests.helpers import cluster, snapshot

        self.now = T(MON, 19, 15)
        admin = resv("nperrin", T(TUE, 8), T(TUE, 14), queue="admin", state="waiting")
        job = resv("tboulet", T(MON, 0), T(MON, 22), queue="p3", kind="B", now=self.now)
        self.abaca = dict(site="nancy", cores=256, queues=("abaca", "admin", "production"), access="p3", max_walltime=48 * H)
        self.snap = snapshot(self.now, [cluster("grdix", 2, busy={1: [admin], 2: [job, admin]}, **self.abaca)])

    def ask(self, when, want=None, **kw):
        return [p.request for p in make_plan(self.snap, cfg(), [want or Want("grdix", 1)], when, **kw).items]

    def test_short_asks_for_the_first_slot(self):
        [r] = self.ask(When(short=True))
        self.assertEqual((r.walltime, r.est_start), (12 * H + 38 * 60, self.now))
        self.assertIn("walltime=12:38:00", " ".join(r.argv()))
        self.assertTrue(any("first slot" in n for n in r.notes), r.notes)
        self.assertTrue(any("within 5min" in n for n in r.notes), r.notes)

    def test_two_jobs_take_the_first_two_slots(self):
        a, b = self.ask(When(short=True), Want("grdix", 2))
        self.assertEqual((a.walltime, a.est_start), (12 * H + 38 * 60, self.now))
        self.assertEqual((b.walltime, b.est_start), (9 * H + 42 * 60, T(MON, 22, 1)))
        self.assertTrue(any("within 15min" in n for n in b.notes), b.notes)

    def test_one_job_on_two_nodes_waits_for_both(self):
        [r] = self.ask(When(short=True), Want("grdix", 2), split=False)
        self.assertEqual((r.nodes, r.walltime, r.est_start), (2, 9 * H + 42 * 60, T(MON, 22, 1)))

    def test_a_named_node_takes_its_own_slot(self):
        [r] = self.ask(When(short=True), Want("grdix", 1, ["grdix-2"]))
        self.assertEqual((r.hosts, r.walltime, r.est_start), (["grdix-2"], 9 * H + 42 * 60, T(MON, 22, 1)))

    def test_the_estimate_follows_the_length_asked(self):
        [r] = self.ask(When(duration=4 * H), Want("grdix", 1, ["grdix-2"]))
        self.assertEqual((r.walltime, r.est_start), (4 * H, T(MON, 22, 1)))
        [r] = self.ask(When(duration=12 * H), Want("grdix", 1, ["grdix-2"]))  # too long for what is left before the reservation
        self.assertEqual((r.walltime, r.est_start), (12 * H, T(TUE, 14, 1)))
        [r] = self.ask(When(duration=2 * H, short=True))  # less than the first slot: the length asked decides
        self.assertEqual((r.walltime, r.est_start), (2 * H, self.now))
        self.assertFalse(any("first slot" in n for n in r.notes), r.notes)

    def test_a_full_length_job_says_what_would_start_sooner(self):
        [r] = self.ask(When())
        self.assertEqual((r.walltime, r.est_start), (48 * H, T(TUE, 14, 1)))
        self.assertIn("a shorter job, 12h38, would start now: s on the board, --short on the command line", r.notes)

    def test_a_first_slot_job_is_checked_again_when_submitted(self):
        from tests.helpers import my_job, snapshot

        item = make_plan(self.snap, cfg(), [Want("grdix", 1)], When(short=True)).items[0]
        self.assertTrue(item.first_slot)
        self.assertIsNone(plan.finalize(item, self.snap, self.now, cfg()))
        # the same job asked once more after it was submitted: OAR has not placed the first one yet, but that one
        # takes the slot, and a second job of that length would wait until after the reservation
        mine = resv("me", 0, item.request.walltime, queue="p3", kind="B", state="waiting")
        later = snapshot(self.now, list(self.snap.clusters.values()), jobs=[my_job("nancy", mine, [], {"grdix": 0})])
        problem = plan.finalize(item, later, self.now, cfg())
        self.assertIn("the slot this job was cut for is taken", problem)
        self.assertIn("A job of 12h38 would now start Tue 14:01, no sooner than one of 48h", problem)
        # and the board no longer offers it: asked again, the first slot is the next one
        [r] = [p.request for p in make_plan(later, cfg(), [Want("grdix", 1)], When(short=True)).items]
        self.assertEqual((r.walltime, r.est_start), (9 * H + 42 * 60, T(MON, 22, 1)))
        # a full-length job is not concerned
        full = make_plan(later, cfg(), [Want("grdix", 1)], When()).items[0]
        self.assertFalse(full.first_slot)
        self.assertIsNone(plan.finalize(full, later, self.now, cfg()))

    def test_short_where_nothing_shorter_starts_sooner(self):
        from tests.helpers import cluster, snapshot

        free = snapshot(self.now, [cluster("grdix", 2, **self.abaca)])
        plan = make_plan(free, cfg(), [Want("grdix", 1)], When(short=True))
        r = plan.items[0].request
        self.assertEqual((r.walltime, r.est_start), (48 * H, self.now))
        self.assertTrue(any("nothing shorter" in n for n in plan.notes), plan.notes)


class NodesUp(unittest.TestCase):
    def test_an_immediate_reservation_names_the_nodes_that_are_up(self):
        # 2026-11-03: OAR put an immediate reservation on a powered-off paradoxe node, whose wake-up failed
        now = T(MON, 13, 10)
        snap = platform(now)
        snap.clusters["yeti"].nodes[1].hard = "standby"
        r = book(snap, "yeti", When(slot="now")).items[0].request
        self.assertEqual((r.among, r.hosts), (["yeti-1", "yeti-3", "yeti-4"], []))
        self.assertIn("host in ('yeti-1.grenoble.grid5000.fr','yeti-3.grenoble.grid5000.fr','yeti-4.grenoble.grid5000.fr')", r.argv()[-1])
        self.assertTrue(any("nodes that are up now" in n for n in r.notes), r.notes)
        r = book(snap, "yeti:4", When(slot="now")).items[0].request  # not enough nodes up: no restriction
        self.assertEqual(r.among, [])
        self.assertTrue(any("powered off" in n for n in r.notes), r.notes)
        r = book(snap, "yeti", When(slot="tonight")).items[0].request  # later: the state now says nothing
        self.assertEqual(r.among, [])
        self.assertIn("{cluster='yeti'}/nodes=1", r.argv()[-1])
        r = book(platform(now), "yeti", When(slot="now")).items[0].request  # every node up: nothing to exclude
        self.assertEqual(r.among, [])


class Avoid(unittest.TestCase):
    def test_avoided_nodes_are_never_asked_for(self):
        now = T(MON, 13, 10)
        snap = platform(now)
        r = book(snap, "yeti:2", When(slot="tonight"), cfg=cfg(avoid=["yeti-4", "dahu-1"])).items[0].request
        self.assertEqual((r.avoid, r.nodes), (["yeti-4"], 2))  # only this cluster's nodes go in the clause
        self.assertEqual(r.argv()[-1], "{cluster='yeti' AND host not in ('yeti-4.grenoble.grid5000.fr')}/nodes=2,walltime=13:55:00")
        self.assertEqual(book(snap, "yeti:max", When(slot="tonight"), cfg=cfg(avoid=["yeti-4"])).items[0].request.nodes, 3)
        # a node named on purpose is taken, and no clause is sent
        r = book(snap, "yeti-4", When(slot="tonight"), cfg=cfg(avoid=["yeti-4"])).items[0].request
        self.assertEqual((r.hosts, r.avoid), (["yeti-4"], []))
        # a queued job carries the clause in -p
        r = book(snap, "grdix:2", cfg=cfg(avoid=["grdix-3"])).items[0].request
        self.assertEqual(r.avoid, ["grdix-3"])
        self.assertIn("cluster='grdix' AND host not in ('grdix-3.nancy.grid5000.fr')", r.argv())


class Duration(unittest.TestCase):
    def test_the_earliest_window_of_the_length_asked(self):
        now = T(MON, 13, 10)
        a = resv("bob", T(MON, 16), T(TUE, 9), now=now)  # yeti-1 is free now, until 16:00
        b = resv("ann", T(MON, 9), T(MON, 15), now=now)  # yeti-2 frees up at 15:00, then free all afternoon
        gone = resv("eve", T(MON, 9), T(TUE, 9), now=now)
        snap = platform(now, yeti={"busy": {1: [a], 2: [b], 3: [gone], 4: [gone]}})
        # without a duration: the longest window, on yeti-2
        r = book(snap, "yeti", When(slot="now")).items[0].request
        self.assertEqual((r.start, r.end), (T(MON, 15, 2), T(MON, 18, 55)))  # ann's job ends at 15:00:00: OAR's gap
        # two hours: yeti-1 can do that right away
        r = book(snap, "yeti", When(slot="now", duration=2 * H)).items[0].request
        self.assertEqual((r.start, r.walltime), (T(MON, 13, 11), 2 * H))
        # three and a half hours: only yeti-2 can, from 15:00
        r = book(snap, "yeti", When(slot="now", duration=3 * H + 1800)).items[0].request
        self.assertEqual((r.start, r.walltime), (T(MON, 15, 2), 3 * H + 1800))
        # five hours: nobody can, refused with what is possible
        pl = book(snap, "yeti", When(slot="now", duration=5 * H))
        self.assertFalse(pl.items)
        self.assertIn("--clip", pl.problems[0])
