import random
import unittest

from magrid import avail, cal, checker, policy
from tests.helpers import FRI, H, MON, MON2, SAT, THU, TUE, WED, T, cfg, cluster, my_job, platform, resv, snapshot

M = 300  # the default margin


def offer(snap, cname, slot_name, now=None):
    now = snap.now if now is None else now
    slot = avail.find_slot(avail.slots(now), slot_name)
    return avail.offer_for(snap, snap.clusters[cname], slot, margin=M, besteffort_walltime=48 * H, now=now)


class Slots(unittest.TestCase):
    def labels(self, now):
        return [s.label for s in avail.slots(now)]

    def test_monday_afternoon(self):
        self.assertEqual(self.labels(T(MON, 13, 10)), ["now", "tonight", "tomorrow", "Tue night", "Wed day", "weekend"])

    def test_friday_evening_is_the_weekend(self):
        s = avail.slots(T(FRI, 20))
        self.assertEqual([x.label for x in s], ["now", "Mon day", "Mon night", "Tue day", "Tue night"])
        self.assertEqual(s[0].period.flavour, "weekend")
        self.assertEqual(avail.find_slot(s, "weekend"), s[0])

    def test_small_hours(self):
        self.assertEqual(self.labels(T(TUE, 2))[:3], ["now", "today", "tonight"])

    def test_now_starts_on_a_whole_minute_soon(self):
        now = T(MON, 13, 10, 17)
        s = avail.slots(now)[0]
        self.assertEqual(s.start % 60, 0)
        self.assertTrue(avail.LEAD <= s.start - now < avail.LEAD + 60)

    def test_find_slot(self):
        s = avail.slots(T(MON, 13, 10))
        self.assertEqual(avail.find_slot(s, "tonight").period.start, T(MON, 19))
        self.assertEqual(avail.find_slot(s, "night").period.start, T(MON, 19))
        self.assertEqual(avail.find_slot(s, "weekend").period.start, T(FRI, 19))
        self.assertEqual(avail.find_slot(s, "tomorrow").period.start, T(TUE, 9))
        self.assertIsNone(avail.find_slot(s, "nonsense"))


class Reserve(unittest.TestCase):
    def test_daytime_quota_shrinks_with_the_node_count(self):
        now = T(MON, 13, 10)
        snap = platform(now)
        o = offer(snap, "yeti", "now")
        self.assertEqual((o.count, o.best.start, o.best.end), (4, T(MON, 13, 11), T(MON, 18, 55)))
        w2 = avail.window_for(snap, o, 2, M)
        self.assertEqual((w2.end - w2.start, w2.limited_by), (4 * H, "quota"))  # 8 node-hours over 2 nodes
        w4 = avail.window_for(snap, o, 4, M)
        self.assertEqual(w4.end - w4.start, 2 * H)
        self.assertEqual(avail.max_nodes(snap, o, M), 4)

    def test_quota_already_used(self):
        now = T(MON, 13, 10)
        snap = platform(now, used={"yeti": {MON: 7 * H * 64}})  # 7 of the 8 node-hours are gone
        o = offer(snap, "yeti", "now")
        self.assertEqual(o.best.end - o.best.start, H)
        self.assertEqual(o.best.limited_by, "quota")
        snap = platform(now, used={"yeti": {MON: 8 * H * 64}})
        o = offer(snap, "yeti", "now")
        self.assertEqual((o.best.end - o.best.start, o.best.limited_by), (H, "short"))  # the hour that is always allowed

    def test_night_and_weekend_windows(self):
        now = T(WED, 19, 30)
        snap = platform(now)
        o = offer(snap, "yeti", "weekend")
        self.assertEqual((o.best.start, o.best.end, o.count, o.blocked), (T(FRI, 19), T(MON2, 8, 55), 4, ""))
        o = offer(snap, "dahu", "Thu night")
        self.assertEqual((o.best.start, o.best.end), (T(THU, 19), T(FRI, 8, 55)))

    def test_weekend_cannot_be_reserved_more_than_48h_ahead(self):
        snap = platform(T(MON, 13, 10))
        o = offer(snap, "yeti", "weekend")
        self.assertIn("48 h ahead", o.blocked)
        self.assertEqual(o.opens, T(WED, 19))
        self.assertFalse(o.bookable)
        self.assertEqual(offer(platform(T(MON, 13, 10), level="gold"), "yeti", "weekend").blocked, "")

    def test_reservation_limit(self):
        now = T(MON, 13, 10)
        mine = [resv("me", T(MON, 19), T(TUE, 9), now=now) for _ in range(2)]
        from tests.helpers import my_job
        snap = platform(now, jobs=[my_job("grenoble", r) for r in mine])
        self.assertIn("limit is 2", offer(snap, "yeti", "tonight").blocked)
        self.assertEqual(offer(snap, "yeti", "now").blocked, "")  # starts within the hour: exempt

    def test_after_1700_now_runs_through_the_night(self):
        now = T(MON, 17, 5)
        o = offer(platform(now), "yeti", "now")
        self.assertEqual((o.best.start, o.best.end), (T(MON, 17, 6), T(TUE, 8, 55)))
        self.assertEqual(o.best.verdict.daytime, {})
        now = T(FRI, 17, 5)
        self.assertEqual(offer(platform(now), "yeti", "now").best.end, T(MON2, 8, 55))

    def test_after_midnight_now_may_reach_into_the_day(self):
        now = T(TUE, 0, 30)
        snap = platform(now)
        o = offer(snap, "yeti", "now")
        self.assertEqual(o.best.end, T(TUE, 17))  # 09:00 + 8 node-hours
        self.assertEqual(avail.window_for(snap, o, 1, M, prefer="short").end, T(TUE, 8, 55))
        self.assertEqual(offer(snap, "dahu", "now").best.end, T(TUE, 18, 55))

    def test_someone_else_comes_after(self):
        now = T(MON, 13, 10)
        other = resv("bob", T(MON, 16), T(TUE, 7), now=now)
        snap = platform(now, dahu={"busy": {i: [other] for i in range(1, 6)}})
        o = offer(snap, "dahu", "now")
        self.assertEqual((o.count, o.best.end), (1, T(MON, 18, 55)))  # dahu-6 is free all afternoon
        w = avail.window_for(snap, o, 3, M)
        self.assertEqual((w.end, w.limited_by), (T(MON, 15, 58), "next"))  # 15:58:59 is the last second OAR allows
        o = offer(snap, "dahu", "tonight")
        self.assertEqual((o.count, o.best.start), (1, T(MON, 19)))

    def test_busy_now_free_later(self):
        now = T(MON, 13, 10)
        running = resv("bob", T(MON, 9), T(MON, 15), now=now)
        snap = snapshot(now, [cluster("yeti", 2, busy={1: [running], 2: [running]})])
        o = offer(snap, "yeti", "now")
        self.assertEqual((o.best.start, o.best.end, o.count), (T(MON, 15, 2), T(MON, 18, 55), 2))  # OAR's gap, then a whole minute
        self.assertEqual(o.windows[0].blocker.user, "bob")

    def test_dead_nodes_and_full_cluster(self):
        now = T(MON, 13, 10)
        running = resv("bob", T(MON, 9), T(MON2, 9), now=now)
        snap = snapshot(now, [cluster("yeti", 3, busy={1: [running], 2: [running]}, dead=(3,))])
        o = offer(snap, "yeti", "tonight")
        self.assertIsNone(o.best)
        self.assertFalse(o.bookable)

    def test_besteffort_jobs_do_not_block_a_reservation(self):
        now = T(MON, 13, 10)
        be = resv("bob", T(MON, 9), T(TUE, 9), queue="besteffort", kind="B", types=("besteffort",), now=now)
        snap = snapshot(now, [cluster("yeti", 1, busy={1: [be]})])
        self.assertEqual(offer(snap, "yeti", "now").count, 1)

    def test_maintenance_blocks(self):
        now = T(MON, 13, 10)
        maint = resv("admin", T(MON, 22), T(TUE, 2), queue="admin", types=("maintenance", "placeholder=maintenance"), now=now)
        snap = snapshot(now, [cluster("yeti", 1, busy={1: [maint]})])
        o = offer(snap, "yeti", "tonight")
        self.assertEqual((o.best.start, o.best.end), (T(TUE, 2, 2), T(TUE, 8, 55)))

    def test_busy_intervals_carry_oar_gap(self):
        now = T(MON, 13, 10)
        r = resv("bob", T(TUE, 9), T(TUE, 12), now=now)
        node = cluster("yeti", 1, busy={1: [r]}).nodes[0]
        self.assertEqual(node.busy(now)[0][:2], (T(TUE, 9) - 61, T(TUE, 12) + 61))
        self.assertEqual(node.free_from(now)[0], (now, T(TUE, 9) - 61))
        node = cluster("larochette", 1, site="luxembourg", busy={1: [r]}).nodes[0]  # 120 s there
        self.assertEqual(node.busy(now)[0][:2], (T(TUE, 9) - 121, T(TUE, 12) + 121))

    def test_the_gap_depends_on_the_site(self):
        # 2026-11-03: a reservation at 12:50 on larochette after a job ending at 12:48:00 was refused by
        # Luxembourg's OAR ("could run at 12:50:01"), whose security time is 120 s, not Grenoble's 60 s
        now = T(MON, 11, 10)
        for name, site, expected in (("yeti", "grenoble", T(MON, 12, 50)), ("larochette", "luxembourg", T(MON, 12, 51))):
            r = resv("bob", T(MON, 9), T(MON, 12, 48), now=now)
            snap = snapshot(now, [cluster(name, 1, site=site, busy={1: [r]})])
            self.assertEqual(offer(snap, name, "now").best.start, expected, site)

    def test_oar_gap_after_a_job_ending_on_the_hour(self):
        # 2026-10-25, grenoble: admin jobs held every yeti node until Mon 19:00:00 and OAR answered
        # "could run at 19:01:01" to a reservation at 19:00 (60 s of security time, plus the second
        # its timeline counts). The night window must open on the next whole minute, with every node.
        now = T(MON, 13, 10)
        admin = resv("staff", T(MON, 9), T(MON, 19), queue="admin", types=("deploy", "exotic"), now=now)
        snap = snapshot(now, [cluster("yeti", 4, busy={1: [admin], 2: [admin], 4: [admin]}, dead=(3,))])
        o = offer(snap, "yeti", "tonight")
        self.assertEqual((o.best.start, o.best.end, o.count, o.best.limited_by), (T(MON, 19, 2), T(TUE, 8, 55), 3, "period"))
        self.assertEqual([w.blocker.user for w in o.windows if w.blocker], ["staff"] * 3)
        self.assertEqual(avail.window_for(snap, o, 3, M).start, T(MON, 19, 2))
        # one node free all day: 19:02 with three nodes beats 19:00 with one
        snap = snapshot(now, [cluster("yeti", 4, busy={1: [admin], 2: [admin]}, dead=(3,))])
        o = offer(snap, "yeti", "tonight")
        self.assertEqual((o.best.start, o.count), (T(MON, 19, 2), 3))

    def test_avoided_nodes_are_listed_but_never_offered(self):
        now = T(MON, 13, 10)
        snap = snapshot(now, [cluster("yeti", 3)])
        slot = avail.find_slot(avail.slots(now), "tonight")
        o = avail.reserve_offer(snap, snap.clusters["yeti"], slot, M, avoid=["yeti-2"])
        self.assertEqual((o.count, [w.node.name for w in o.windows if w.avoided]), (2, ["yeti-2"]))
        self.assertEqual(avail.max_nodes(snap, o, M), 2)
        self.assertNotIn("yeti-2", [n.name for n in avail.window_for(snap, o, 2, M).nodes])
        r = avail.restricted(snap, o, ["yeti-3"], M)  # one node by name
        self.assertEqual((r.count, [n.name for n in r.best.nodes]), (1, ["yeti-3"]))
        self.assertIsNone(avail.restricted(snap, o, ["yeti-2"], M).best)  # avoided: no window
        # queued jobs: the node is not estimated either
        q = avail.offer_for(platform(now), platform(now).clusters["grdix"], avail.slots(now)[0], margin=M,
                            besteffort_walltime=48 * H, avoid=["grdix-1"])  # fmt: skip
        self.assertEqual(([n.name for _, n in q.est], [w.node.name for w in q.windows if w.avoided]), (["grdix-2", "grdix-3"], ["grdix-1"]))

    def test_oar_gap_before_the_next_job(self):
        now = T(MON, 13, 10)
        nxt = resv("bob", T(TUE, 8, 30), T(TUE, 12), now=now)
        snap = snapshot(now, [cluster("yeti", 1, busy={1: [nxt]})])
        o = offer(snap, "yeti", "tonight")
        self.assertEqual((o.best.end, o.best.limited_by), (T(TUE, 8, 28), "next"))  # 08:28:59 is the last second allowed
        nxt = resv("bob", T(TUE, 9), T(TUE, 12), now=now)  # at 09:00 sharp the policy's margin rules
        snap = snapshot(now, [cluster("yeti", 1, busy={1: [nxt]})])
        self.assertEqual(offer(snap, "yeti", "tonight").best.end, T(TUE, 8, 55))


class Queue(unittest.TestCase):
    def test_free_now(self):
        now = T(MON, 13, 10)
        o = offer(platform(now), "grdix", "now")
        self.assertEqual((o.mode, o.queue, o.walltime), ("queue", "p3", 48 * H))
        self.assertEqual([t for t, _ in o.est], [now] * 3)

    def test_node_walltime_limit(self):
        o = offer(platform(T(MON, 13, 10), grdix={"max_walltime": 24 * H}), "grdix", "now")
        self.assertEqual(o.walltime, 24 * H)

    def test_higher_priorities_go_first_lower_ones_do_not(self):
        now = T(MON, 13, 10)
        running = resv("a", T(MON, 9), T(MON, 16), queue="p2", kind="B", now=now)
        p1_waiting = resv("b", T(MON, 16), T(MON, 20), queue="p1", kind="B", state="waiting")
        p4_waiting = resv("c", T(MON, 16), T(TUE, 16), queue="p4", kind="B", state="waiting")
        be = resv("d", T(MON, 9), T(TUE, 9), queue="besteffort", kind="B", types=("besteffort",), now=now)
        snap = platform(now, grdix={"busy": {1: [running, p1_waiting], 2: [running, p4_waiting], 3: [be]}})
        o = offer(snap, "grdix", "now")
        est = {n.name: t for t, n in o.est}
        self.assertEqual(est, {"grdix-1": T(MON, 20, 1), "grdix-2": T(MON, 16, 1), "grdix-3": now})  # OAR's gap, to the minute
        self.assertEqual(o.ahead, 1)

    ABACA = dict(site="nancy", cores=72, queues=("abaca", "admin", "production"), access="p3", max_walltime=24 * H)

    def test_a_shorter_job_that_starts_sooner(self):
        # 2026-11-18, grosminet: p3 jobs until 02:21, then an admin reservation from 08:00 to 14:00. A job
        # of the full 24 h starts at 14:01. A shorter one fits before the reservation, with a quarter of
        # an hour left for the node to come back from the jobs before it
        now = T(MON, 19, 15)
        running = resv("ishah", T(MON, 18, 21), T(TUE, 2, 21), queue="p3", kind="B", types=(), now=now)
        evicted = resv("ishah", T(MON, 18, 19), T(TUE, 2, 19), queue="besteffort", kind="B", types=("besteffort",), now=now)
        admin = resv("nperrin", T(TUE, 8), T(TUE, 14), queue="admin", state="waiting")
        snap = snapshot(now, [cluster("grosminet", 1, busy={1: [evicted, running, admin]}, **self.ABACA)])
        o = offer(snap, "grosminet", "now")
        self.assertEqual((o.walltime, o.est[0][0]), (24 * H, T(TUE, 14, 1)))
        self.assertEqual((o.short_walltime, o.short_est[0][0]), (5 * H + 21 * 60, T(TUE, 2, 22)))
        w = o.windows[0]  # the node's first free stretch, what follows it, and who holds the node for good
        self.assertEqual((w.start, w.until, w.next.user), (T(TUE, 2, 22), T(TUE, 8) - 61, "nperrin"))
        self.assertEqual((w.blocker.queue, w.blocker.end), ("p3", T(TUE, 2, 21)))
        # nothing shorter is offered when a full-length job starts as soon
        free = snapshot(now, [cluster("grosminet", 1, **self.ABACA)])
        self.assertEqual(offer(free, "grosminet", "now").short_walltime, 0)
        only_running = snapshot(now, [cluster("grosminet", 1, busy={1: [running]}, **self.ABACA)])
        self.assertEqual(offer(only_running, "grosminet", "now").short_walltime, 0)

    def test_the_first_slot_on_several_nodes(self):
        # a reservation at 08:00 on the whole cluster. Node 1 is idle until then, node 2 comes back from a
        # job at 22:00, node 3 at 07:30
        now = T(MON, 19, 15)
        admin = resv("nperrin", T(TUE, 8), T(TUE, 14), queue="admin", state="waiting")
        a = resv("tboulet", T(MON, 0), T(MON, 22), queue="p3", kind="B", now=now)
        b = resv("hhutin", T(MON, 0), T(TUE, 7, 30), queue="p3", kind="B", now=now)
        c = cluster("grdix", 3, busy={1: [admin], 2: [a, admin], 3: [b, admin]}, **dict(self.ABACA, max_walltime=48 * H))
        snap = snapshot(now, [c])
        n1, n2, n3 = c.nodes
        slot = avail.first_slot(c.nodes, now, "p3", 48 * H, 300)  # idle now: the margin is all that is kept back
        self.assertEqual((slot.length, slot.start, slot.spare, slot.nodes), (12 * H + 38 * 60, now, 300, [n1]))
        slot = avail.first_slot([n2, n3], now, "p3", 48 * H, 300)  # back from a job: a quarter of an hour for that
        self.assertEqual((slot.length, slot.start, slot.spare, slot.nodes), (9 * H + 42 * 60, T(MON, 22, 1), 900, [n2]))
        both = avail.first_slot(c.nodes, now, "p3", 48 * H, 300, 2)  # two nodes at once: when the second is free
        self.assertEqual((both.length, both.start, both.nodes), (9 * H + 42 * 60, T(MON, 22, 1), [n1, n2]))
        self.assertFalse(avail.first_slot([n3], now, "p3", 48 * H, 300))  # 28 minutes before the reservation: too short
        # a best-effort job gives way to a p3 job at once, but the node has to come back from it all the same
        n1.resvs.append(resv("erin", T(MON, 12), T(TUE, 12), queue="besteffort", kind="B", types=("besteffort",), now=now))
        slot = avail.first_slot([n1], now, "p3", 48 * H, 300)
        self.assertEqual((slot.length, slot.start, slot.spare), (12 * H + 28 * 60, now, 900))
        n1.resvs.pop()
        self.assertFalse(avail.first_slot(c.nodes, now, "p3", 12 * H, 300))  # 12 h fit on node 1 now: nothing shorter is sooner
        o = offer(snap, "grdix", "now")
        self.assertEqual((o.short_walltime, o.short_est[0]), (12 * H + 38 * 60, (now, n1)))
        n1.hard = "absent"  # when it comes back is not known: the slot is taken on a node that is up
        self.assertEqual(avail.first_slot(c.nodes, now, "p3", 48 * H, 300).nodes, [n2])
        o = offer(snap, "grdix", "now")
        self.assertEqual((o.short_walltime, o.short_est[0]), (9 * H + 42 * 60, (T(MON, 22, 1), n2)))
        named = avail.restricted(snap, o, ["grdix-3"], 300)  # limited to a node that has nothing shorter to give
        self.assertEqual((named.short_walltime, named.short_est), (0, []))

    def test_a_queued_job_of_mine_takes_its_slot_before_oar_places_it(self):
        # 2026-11-19, grosminet at 00:22: a job of 5h21 submitted seven minutes earlier waits for the stretch
        # from 02:22. The platform gives it no predicted start, so the stretch looked free and was offered again
        now = T(MON, 0, 22)
        running = resv("ishah", T(MON, 0) - 4 * H, T(MON, 2, 21), queue="p3", kind="B", types=(), now=now)
        admin = resv("nperrin", T(MON, 8), T(MON, 14), queue="admin", state="waiting")
        c = cluster("grosminet", 1, busy={1: [running, admin]}, **self.ABACA)
        self.assertEqual(offer(snapshot(now, [c]), "grosminet", "now").short_walltime, 5 * H + 21 * 60)
        mine = resv("me", 0, 5 * H + 21 * 60, queue="p3", kind="B", state="waiting", job_id=7051583)
        snap = snapshot(now, [c], jobs=[my_job("nancy", mine, [], {"grosminet": 0})])
        o = offer(snap, "grosminet", "now")
        self.assertEqual((o.short_walltime, o.est[0][0]), (0, T(MON, 14, 1)))  # nothing shorter is left to offer
        self.assertEqual((o.windows[0].start, o.windows[0].next), (T(MON, 14, 1), None))
        self.assertEqual(c.nodes[0].resvs, [running, admin])  # the snapshot keeps what the platform said
        # once OAR has placed it, it is not counted twice
        placed = resv("me", T(MON, 2, 22), T(MON, 7, 43), queue="p3", kind="B", state="waiting", job_id=7051583)
        c2 = cluster("grosminet", 1, busy={1: [running, placed, admin]}, **self.ABACA)
        snap2 = snapshot(now, [c2], jobs=[my_job("nancy", placed, ["grosminet-1"], {"grosminet": 72})])
        self.assertIs(avail.placed_pending(snap2, c2, now), c2.nodes)
        self.assertEqual(offer(snap2, "grosminet", "now").est[0][0], T(MON, 14, 1))
        # an idle node that a job of mine is about to take is not free for the next one. The queue is still the one
        # it was submitted to: it counts as a job of the nodes' own queue
        idle = cluster("grosminet", 1, **self.ABACA)
        full = resv("me", 0, 24 * H, queue="abaca", kind="B", state="waiting")
        o = offer(snapshot(now, [idle], jobs=[my_job("nancy", full, [], {"grosminet": 0})]), "grosminet", "now")
        self.assertEqual(o.est[0][0], now + 24 * H + 60)

    def test_a_pending_job_goes_where_its_request_says(self):
        now = T(MON, 19, 15)
        c = cluster("grdix", 3, **dict(self.ABACA, max_walltime=48 * H))
        named = my_job("nancy", resv("me", 0, 48 * H, queue="p3", kind="B", state="waiting"), [], {"grdix": 0})
        named.properties = "((host in ('grdix-2.nancy.grid5000.fr')) AND nodeset in ('grdix')) AND deploy = 'YES'"
        nodes = avail.placed_pending(snapshot(now, [c], jobs=[named]), c, now)
        self.assertEqual([len(n.resvs) for n in nodes], [0, 1, 0])
        but = my_job("nancy", resv("me", 0, 48 * H, queue="p3", kind="B", state="waiting"), [], {"grdix": 0})
        but.properties = "((cluster='grdix' AND host not in ('grdix-1.nancy.grid5000.fr')) AND nodeset in ('grdix'))"
        but.resv.cores = 2 * 72  # two nodes in one job, as OAR's message says once it has looked at it
        nodes = avail.placed_pending(snapshot(now, [c], jobs=[but]), c, now)
        self.assertEqual([len(n.resvs) for n in nodes], [0, 1, 1])
        # a job just submitted, which OAR has answered for: it is put where OAR said, not where it would fit first
        answered = resv("me", T(MON, 22), T(TUE, 22), queue="abaca", kind="B", state="waiting")
        told = my_job("nancy", answered, ["grdix-3"], {"grdix": 72})
        nodes = avail.placed_pending(snapshot(now, [c], jobs=[told]), c, now)
        self.assertEqual([[(r.start, r.queue) for r in n.resvs] for n in nodes], [[], [], [(T(MON, 22), "p3")]])
        # a best-effort job of mine holds nothing against a regular job, and one without a length cannot be placed
        soft = my_job("nancy", resv("me", 0, 4 * H, queue="besteffort", kind="B", state="waiting"), [], {"grdix": 0})
        none = my_job("nancy", resv("me", 0, 0, queue="p3", kind="B", state="waiting"), [], {"grdix": 0})
        self.assertIs(avail.placed_pending(snapshot(now, [c], jobs=[soft, none]), c, now), c.nodes)

    def test_a_cluster_that_is_down_is_not_closed_to_the_user(self):
        # 2026-11-29: grosminet, its one node suspected, read "your group has no access to this cluster"
        now = T(MON, 13)
        c = cluster("grosminet", 1, **self.ABACA)
        c.nodes[0].hard = "suspected"
        o = offer(snapshot(now, [c]), "grosminet", "now")
        self.assertEqual((o.mode, o.queue, o.walltime, o.est), ("queue", "p3", 24 * H, []))
        self.assertEqual((o.blocked, o.bookable), ("grosminet-1 is suspected", False))
        several = cluster("grdix", 3, dead=(1, 2), **self.ABACA)
        several.nodes[2].hard = "suspected"
        self.assertEqual(offer(snapshot(now, [several]), "grdix", "now").blocked, "all 3 nodes are down (dead, suspected)")
        several.nodes[2].hard = "alive"  # one node up is enough: the cluster is offered as before
        o = offer(snapshot(now, [several]), "grdix", "now")
        self.assertEqual((o.blocked, [n.name for _, n in o.est]), ("", ["grdix-3"]))
        closed = cluster("gros", 2, site="nancy", queues=("abaca", "admin", "production"), access="none")
        o = offer(snapshot(now, [closed]), "gros", "now")
        self.assertEqual((o.mode, o.blocked), ("none", "your group has no access to this cluster"))

    def test_besteffort_only_cluster(self):
        now = T(MON, 13, 10)
        holder = resv("bob", T(MON, 9), T(MON, 18), queue="p1", kind="B", now=now)
        o = offer(platform(now, roazhon15={"busy": {1: [holder]}}), "roazhon15", "now")
        self.assertEqual((o.mode, o.queue, o.est[0][0]), ("besteffort", "besteffort", T(MON, 18, 2)))  # rennes: 120 s
        self.assertEqual(offer(platform(now, level="bronze"), "roazhon15", "now").blocked[:11], "best-effort")

    def test_no_access(self):
        now = T(MON, 13, 10)
        snap = snapshot(now, [cluster("secret", 2, queues=("abaca",), access="none")])
        o = offer(snap, "secret", "now")
        self.assertEqual(o.mode, "none")
        self.assertFalse(o.bookable)


class EverythingOfferedIsLegal(unittest.TestCase):
    """Random platforms at random times: every window magrid offers passes the
    planner's rules and the port of the official checker, and overlaps no
    reservation on the nodes it names."""

    def test_random(self):
        rng = random.Random(3)
        days = [MON, TUE, WED, THU, FRI, SAT, MON2]
        checked = 0
        for _ in range(250):
            now = cal.at(rng.choice(days), rng.randrange(24), rng.randrange(60), rng.randrange(60))
            busy = {}
            for i in range(1, 7):
                t = now - rng.randrange(0, 6 * H)
                lst = []
                for _ in range(rng.randrange(0, 4)):
                    t += rng.randrange(0, 20 * H)
                    e = t + rng.randrange(1800, 30 * H)
                    lst.append(resv("x", t, e, now=now))
                    t = e
                busy[i] = lst
            used = {"c": {cal.date_of(now) + cal.ONE_DAY * d: rng.choice([0, 0, 100 * H, 700 * H]) for d in range(4)}}
            c = cluster("c", 6, cores=64, busy=busy)
            c.name = "c"
            snap = snapshot(now, [c], used=used)
            for slot in avail.slots(now):
                o = avail.offer_for(snap, c, slot, margin=M, besteffort_walltime=48 * H)
                for k in range(1, 7):
                    w = avail.window_for(snap, o, k, M)
                    if w is None:
                        break
                    checked += 1
                    self.assertGreaterEqual(w.start, now)
                    self.assertEqual(len(w.nodes), k)
                    v = policy.judge_window(now, w.start, w.end, cores=k * 64, quota=snap.quota("c"))
                    self.assertTrue(v.ok, (now, slot.label, k, w.start, w.end, v.problems))
                    job = checker.Job("n", "me", now, w.start, w.end, w.end - w.start, {"c": k * 64})
                    a = checker.analyze_job(job)
                    self.assertFalse(a.cross_boundaries, (now, w.start, w.end))
                    for d, seconds in v.daytime.items():
                        self.assertLessEqual(used["c"].get(d, 0) + seconds * k * 64, 7200 * 384)
                    for n in w.nodes:
                        for s, e, _r in n.busy(now):
                            self.assertFalse(s < w.end and e > w.start, (n.name, s, e, w.start, w.end))
        self.assertGreater(checked, 1500)


if __name__ == "__main__":
    unittest.main()
