"""From "I want 2 yeti tonight" to checked oarsub commands."""

from __future__ import annotations

import copy
import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Optional

from . import avail, cal, policy
from .avail import LEAD, Offer, Slot, Window
from .config import Config
from .model import Cluster, Snapshot
from .oar import Request, job_types
from .timefmt import fmt_dur, fmt_ts, fmt_when


CLOCK_GUARD = 5  # seconds of doubt about the frontend's clock at the moment of submission


class PlanError(ValueError):
    pass


@dataclass
class Want:
    cluster: str
    count: Optional[int] = 1  # None: as many as possible
    hosts: list[str] = field(default_factory=list)


def parse_want(spec: str, snap: Snapshot, known: set[str]) -> Want:
    """yeti, yeti:2, yeti:max, 2xyeti, or a node name such as yeti-3."""
    spec = spec.strip().lower()
    m = re.fullmatch(r"(\d+)x(.+)", spec)
    if m:
        spec = f"{m.group(2)}:{m.group(1)}"
    name, _, count = spec.partition(":")
    name = name.split(".")[0]
    if name not in known:
        base = re.sub(r"-\d+$", "", name)
        if base in known and base != name:
            if count:
                raise PlanError(f"{spec}: a node name takes no count")
            return Want(base, 1, [name])
        raise PlanError(f"unknown cluster or node: {name}")
    if count in ("", "1"):
        return Want(name, 1)
    if count in ("max", "all", "*"):
        return Want(name, None)
    if not count.isdigit() or int(count) < 1:
        raise PlanError(f"cannot read the node count in {spec!r} (examples: yeti:2, yeti:max)")
    return Want(name, int(count))


def merge_wants(wants: list[Want]) -> list[Want]:
    """yeti-1 yeti-2 becomes one want for two named nodes, and yeti yeti becomes yeti:2."""
    out: dict[str, Want] = {}
    for w in wants:
        cur = out.get(w.cluster)
        if cur is None:
            out[w.cluster] = Want(w.cluster, w.count, list(w.hosts))
        elif cur.hosts and w.hosts:
            cur.hosts += [h for h in w.hosts if h not in cur.hosts]
            cur.count = len(cur.hosts)
        elif cur.hosts or w.hosts:
            raise PlanError(f"{w.cluster}: give either node names or a count, not both")
        elif cur.count is None or w.count is None:
            cur.count = None
        else:
            cur.count += w.count
    return list(out.values())


_COULD_RUN = re.compile(r"could run at (\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})")


def shifted_request(req: Request, answer: str, snap: Snapshot, now: int) -> Optional[Request]:
    """OAR answered "This reservation could run at T" (the gap it keeps after the
    previous job on the nodes): the same reservation from the whole minute after
    T, ending as planned, if the rules still allow it."""
    m = _COULD_RUN.search(answer)
    if m is None or not req.is_reservation:
        return None
    y, mo, d, h, mi, se = (int(x) for x in m.groups())
    start = ceil_minute(cal.at(dt.date(y, mo, d), h, mi, se))
    end = req.start + req.walltime
    if start <= req.start or end - start < avail.MIN_DURATION:
        return None
    c = snap.clusters.get(req.cluster)
    cores = req.nodes * (c.cores_per_node if c else 0)
    v = policy.judge_window(now, start, end, cores=cores, quota=snap.quota(req.cluster), cluster=req.cluster)
    if not v.ok:
        return None
    new = copy.copy(req)
    new.start, new.walltime, new.verdict = start, end - start, v
    new.notes = list(req.notes) + [f"from {fmt_ts(start)} instead of {fmt_ts(req.start)}: OAR keeps a gap after the previous job"]
    return new


def ceil_minute(ts: int) -> int:
    return ((ts + 59) // 60) * 60


@dataclass
class When:
    """When the user wants the machines."""

    slot: Optional[str] = None  # now, tonight, weekend, tomorrow, ... or None for as early as possible
    start: Optional[int] = None  # explicit start
    until: Optional[int] = None  # explicit end
    duration: Optional[int] = None
    short: bool = False  # do not use the 17:00 or after-midnight crossings. Queued clusters: the first slot that exists
    clip: bool = False  # an --until or --for the rules do not allow is shortened instead of refused


@dataclass
class Planned:
    request: Request
    cluster: Cluster
    window: Optional[Window] = None
    floating: bool = False  # starts "now": the start is set again at submission time
    cores: int = 0
    offer: Optional[Offer] = None
    first_slot: bool = False  # a queued job cut to the first slot that exists: checked again at submission time


@dataclass
class Plan:
    items: list[Planned] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    opens: Optional[int] = None  # when something refused only for being too far ahead becomes bookable

    @property
    def ok(self) -> bool:
        return bool(self.items) and not self.problems


def _custom_slot(start: int) -> Slot:
    return Slot("custom", "custom", cal.period_at(start), start)


def _why_no_window(offer: Offer, k: int, now: int, when: Optional[When] = None) -> str:
    """Why nothing can be had. When times were asked for (--from, --until,
    --for), the nodes counted are those free over those times, not those with
    a free stretch somewhere in the period: on 2026-11-28 a request for 20
    paradoxe nodes "from now until 18:55", with every node held for the weekend,
    was answered by "no window within the rules" because 54 of them were free
    for the last two hours before Monday 09:00."""
    c = offer.cluster
    if not c.usable_nodes:
        return f"{c.name}: no usable node (all dead or suspected)"
    timed = when is not None and (when.start is not None or when.until is not None or bool(when.duration))
    if timed:
        a = max(when.start if when.start is not None else offer.slot.start, now)
        b = when.until if when.until is not None else (a + when.duration if when.duration else None)
        free = len({w.node.name for w in offer.windows if w.start and w.start <= a + 120 and (b is None or w.until >= b - 60)})
        if b is not None:
            where = f"from {_span(a, b, now, 'until')}"
        else:
            where = "now" if a <= now + 120 else f"at {fmt_when(a, now)}"
    else:
        free = len({w.node.name for w in offer.windows if w.start})
        where = "in that slot"
    if free == 0:
        soonest = min((-(-e // 60) * 60 for n in c.usable_nodes for _s, e, _b in n.busy(now)[:1]), default=None)
        return f"{c.name}: no node is free {where}" + (f" (the first one frees up {fmt_when(soonest, now)})" if soonest else "")
    if free < k:
        return f"{c.name}: only {free} node{'s' if free > 1 else ''} free {where}, {k} asked"
    return f"{c.name}: no window of at least {fmt_dur(avail.MIN_DURATION)} for {k} node{'s' if k > 1 else ''} within the rules"


def _span(a: int, b: int, now: int, word: str = "to") -> str:
    """now to 18:55, Mon 09:00 to 15:24, Sun 19:13 to Mon 08:55."""
    begin = "now" if a <= now + 120 else fmt_when(a, now)
    same_day = cal.to_dt(a).date() == cal.to_dt(b).date()
    return f"{begin} {word} {fmt_ts(b)[-5:] if same_day else fmt_when(b, now)}"


def _free_elsewhere(snap: Snapshot, cfg: Config, c: Cluster, k: int, now: int, avoid: list[str]) -> str:
    """When k nodes can be had on a cluster, slot by slot, to follow a
    refusal: what the rules and the other reservations leave to k nodes, which
    is often less than the board's figure for one node."""
    found = []
    for slot in avail.slots(now):
        offer = avail.reserve_offer(snap, c, slot, cfg.margin, now, avoid=avoid)
        if offer.blocked or offer.count < 1:
            continue
        w = avail.window_for(snap, offer, k, cfg.margin, now=now)
        if w is not None and (w.start, w.end) not in [(x.start, x.end) for x in found]:
            found.append(w)
        if len(found) == 3:
            break
    if not found:
        return ""
    spans = " · ".join(f"{_span(w.start, w.end, now)} ({fmt_dur(w.duration)})" for w in found)
    return f"{k} node{'s' if k > 1 else ''} can be had {spans}"


def _why_shorter(snap: Snapshot, c: Cluster, w: Window, asked_end: int, k: int, now: int) -> str:
    """Why a window cannot reach the end the user asked for."""
    if w.limited_by == "next":
        return "another reservation follows on the node"
    v = policy.judge_window(now, w.start, asked_end, cores=k * c.cores_per_node, quota=snap.quota(c.name), cluster=c.name)
    if v.problems:
        return v.problems[0].text[0].lower() + v.problems[0].text[1:]
    return "no node is free that long"


def _avoided(cfg: Config, c: Cluster, want: Want) -> list[str]:
    """The nodes of this cluster on the avoid list, except those named on purpose."""
    names = {n.name for n in c.nodes}
    return [a for a in cfg.avoid if a in names and a not in want.hosts]


def _reserve(snap: Snapshot, cfg: Config, c: Cluster, want: Want, when: When, now: int, split: bool,
             waiting: dict[str, int], plan: Plan) -> None:  # fmt: skip
    lvl = snap.level or policy.level("bronze")
    avoid = _avoided(cfg, c, want)
    all_slots = avail.slots(now)
    if when.start is not None:
        candidates = [_custom_slot(when.start)]
    elif when.slot:
        s = avail.find_slot(all_slots, when.slot)
        if s is None:
            raise PlanError(f"unknown slot {when.slot!r} (now, tonight, tomorrow, weekend, ...)")
        candidates = [s]
    else:
        candidates = all_slots  # as early as possible
    last_problem = ""
    nothing_free = False  # the last refusal was for lack of free nodes at the times asked
    for slot in candidates:
        nothing_free = False
        offer = avail.reserve_offer(snap, c, slot, cfg.margin, now, avoid=avoid)
        if want.hosts:
            unknown = [h for h in want.hosts if h not in {n.name for n in c.nodes}]
            if unknown:
                raise PlanError(f"unknown node: {', '.join(unknown)}")
            offer = avail.restricted(snap, offer, want.hosts, cfg.margin, now)
        # "as many as possible": every node that is free for the whole of the best window
        k = want.count if want.count is not None else offer.count
        if k < 1:
            last_problem, nothing_free = _why_no_window(offer, 1, now, when), True
            continue
        until = when.until
        w = avail.window_for(snap, offer, k, cfg.margin, prefer="short" if when.short else None, until=until,
                             not_before=when.start or 0, duration=when.duration, now=now)  # fmt: skip
        if w is None:
            last_problem, nothing_free = _why_no_window(offer, k, now, when), True
            continue
        if when.start is not None and w.start > when.start + 120:
            last_problem = f"{c.name}: not free at {fmt_ts(when.start)} (the first possibility is {fmt_ts(w.start)})"
            continue
        asked_end = when.until if when.until is not None else (w.start + when.duration if when.duration else None)
        if asked_end is not None and w.end < asked_end - 60:
            why = _why_shorter(snap, c, w, asked_end, k, now)
            if not when.clip:
                last_problem = (f"{c.name}: cannot run until {fmt_ts(asked_end)}: {why}. "
                                f"The latest possible end is {fmt_ts(w.end)} (add --clip to take that)")  # fmt: skip
                continue
            plan.notes.append(f"{c.name}: ends at {fmt_ts(w.end)} instead of {fmt_ts(asked_end)}: {why}")
        jobs = k if split else 1
        r6 = policy.judge_reservation(now, w.start, lvl, waiting.get(c.site, 0) + (jobs - 1 if w.start - now >= 3600 else 0), c.site)
        if not r6.ok:
            last_problem = f"{c.name}, {slot.label}: {r6.problems[0].text}"
            opens = policy.reservation_opens(w.start, lvl)
            if opens is not None and opens > now and len(r6.problems) == 1 and "ahead" in r6.problems[0].text:
                plan.opens = opens if plan.opens is None else max(plan.opens, opens)
            if split and jobs > 1:
                last_problem += f" ({jobs} separate jobs were asked for, and without --split it is a single reservation)"
            continue
        floating = slot.is_now and w.start <= now + LEAD + 60
        start = ceil_minute(w.start) if floating else w.start
        if start >= w.end - avail.MIN_DURATION:
            last_problem = f"{c.name}: the window closes too soon"
            continue
        types = job_types(c, cfg.types_for("default"))
        hosts = want.hosts if want.hosts else []
        extra_notes = []
        among: list[str] = []
        if floating and not hosts:
            # OAR may place a reservation on a powered-off node and wake it up, which can fail (2026-11-03: a
            # reservation on paradoxe sat on a node that never came up, and the weekly check counted it as
            # crossing 19:00). When enough nodes are up, the request names them.
            fit = list(dict.fromkeys(x.node.name for x in offer.windows if x.start and x.start <= w.start and x.until >= w.end))
            up = [n for n in fit if c.node(n) is not None and c.node(n).hard == "alive"]
            if k <= len(up) < len(fit):  # some free nodes are not up: keep OAR to the others
                among = up
                extra_notes.append(f"restricted to the {len(up)} nodes that are up now: OAR could otherwise place the job "
                                   f"on a powered-off node, whose wake-up can fail")  # fmt: skip
        if floating and any(n.hard != "alive" for n in w.nodes):
            off = [n.name for n in w.nodes if n.hard != "alive"]
            extra_notes.append(f"{', '.join(off)} {'is' if len(off) == 1 else 'are'} powered off or rebooting: OAR starts "
                               f"the job a few minutes late, when the node is up (the end does not move)")  # fmt: skip
        verdict = copy.deepcopy(w.verdict)
        verdict.merge(r6)
        per = [hosts[i : i + 1] for i in range(k)] if (split and hosts) else None
        for i in range(jobs):
            req = Request(
                site=c.site, cluster=c.name, nodes=(1 if split else k), queue="default", types=types,
                start=start, walltime=w.end - start, hosts=(per[i] if per else hosts), avoid=([] if hosts else avoid),
                among=among, verdict=verdict, notes=avail.explain_window(w, c, now) + extra_notes,
            )  # fmt: skip
            plan.items.append(Planned(req, c, w, floating, cores=req.nodes * c.cores_per_node, offer=offer))
        if w.start - now >= 3600:
            waiting[c.site] = waiting.get(c.site, 0) + jobs
        quota = snap.quota(c.name)
        if quota is not None:
            for day, seconds in w.verdict.daytime.items():
                quota.add(day, seconds * k * c.cores_per_node)
        return
    if nothing_free and len(candidates) == 1 and not want.hosts:  # a time was named: say when the nodes can be had
        hint = _free_elsewhere(snap, cfg, c, want.count or 1, now, avoid)
        if hint:
            last_problem += f". {hint}"
    plan.problems.append(last_problem or f"{c.name}: nothing bookable")


def _queue(snap: Snapshot, cfg: Config, c: Cluster, want: Want, when: When, now: int, split: bool,
           besteffort: bool, plan: Plan) -> None:  # fmt: skip
    if when.start is not None or (when.slot and when.slot != "now"):
        plan.notes.append(
            f"{c.name}: jobs on this cluster are queued, not reserved for a date. Submitted now, "
            f"they start as soon as the scheduler lets them"
        )
    slot = avail.slots(now)[0]
    avoid = _avoided(cfg, c, want)
    offer = avail.queue_offer(snap, c, slot, cfg.besteffort_walltime, besteffort=besteffort, now=now, avoid=avoid,
                              margin=cfg.margin)  # fmt: skip
    if offer.mode == "none" or offer.blocked:
        plan.problems.append(f"{c.name}: {offer.blocked}")
        return
    est = offer.est
    if want.hosts:
        est = [(t, n) for t, n in est if n.name in want.hosts]
        missing = [h for h in want.hosts if h not in {n.name for _, n in est}]
        if missing:
            plan.problems.append(f"{c.name}: cannot use {', '.join(missing)} in the {offer.queue} queue")
            return
    limit = offer.walltime
    asked = when.duration or (when.until - now if when.until else None)
    if asked and asked > limit:
        plan.notes.append(f"{c.name}: {fmt_dur(asked)} asked, the limit in the {offer.queue} queue is {fmt_dur(limit)}")
    walltime = min(limit, asked) if asked else limit
    nodes = [n for _, n in est]
    if walltime != limit:  # the estimate follows the length asked
        est = avail.estimates(nodes, now, walltime, offer.queue)
    k = want.count if want.count is not None else sum(1 for t, _ in est if t <= now + 120) or 1
    if k > len(est):
        plan.problems.append(f"{c.name}: {k} nodes asked, {len(est)} usable in the {offer.queue} queue")
        return
    kind = "besteffort" if offer.mode == "besteffort" else "abaca"
    types = job_types(c, cfg.types_for(kind))
    notes = []
    if offer.mode == "besteffort":
        notes.append("best-effort: killed without notice as soon as a regular job needs the node")
    else:
        notes.append(f"abaca queue {offer.queue}: no day or night rule, and the start is decided by the scheduler")
        if offer.ahead:
            notes.append(f"{offer.ahead} queued job{'s' if offer.ahead > 1 else ''} of equal or higher priority may go first")
    jobs, per = (k, 1) if split else (1, k)
    left = list(nodes)  # each job takes its nodes out, as booking them one at a time would
    shortened = False
    for i in range(jobs):
        hosts = [want.hosts[i]] if (want.hosts and split) else list(want.hosts)
        pool = [n for n in left if n.name in hosts] if (hosts and split) else left
        ranked = avail.estimates(pool, now, walltime, offer.queue)
        length, t, used = walltime, ranked[per - 1][0], [n for _, n in ranked[:per]]
        extra = []
        first = avail.first_slot(pool, now, offer.queue, limit, cfg.margin, per) if offer.mode == "queue" else avail.FirstSlot()
        if first and first.length < walltime and first.start < t - 120:
            if when.short:  # the first slot that exists, not the full length
                length, t, used, shortened = first.length, first.start, first.nodes, True
                extra.append(f"the first slot that exists, where the queue allows up to {fmt_dur(limit)}")
                extra.append(f"it fits before what follows only if it starts within {fmt_dur(first.spare)} of the estimate")
            else:
                starts = "now" if first.start <= now + 120 else fmt_when(first.start, now)
                extra.append(f"a shorter job, {fmt_dur(first.length, exact=True)}, would start {starts}: "
                             "s on the board, --short on the command line")  # fmt: skip
        v = policy.Verdict()
        v.add("queue", True, f"{offer.queue} queue: walltime {fmt_dur(length, exact=True)} of at most {fmt_dur(limit)}")
        req = Request(
            site=c.site, cluster=c.name, nodes=per, queue=("besteffort" if kind == "besteffort" else "abaca"),
            types=types, walltime=length, hosts=hosts, avoid=([] if hosts else avoid), command=cfg.command, verdict=v,
            notes=notes + extra, est_start=t,
        )  # fmt: skip
        plan.items.append(Planned(req, c, None, False, cores=req.nodes * c.cores_per_node, offer=offer,
                                  first_slot=length != walltime))  # fmt: skip
        gone = {n.name for n in used}
        left = [n for n in left if n.name not in gone]
    if when.short and offer.mode == "queue" and walltime == limit and not shortened:
        plan.notes.append(f"{c.name}: nothing shorter starts sooner, so this is the full length")


def make_plans(snap: Snapshot, cfg: Config, asks: list[tuple[Want, When]], *, split: Optional[bool] = None,
               besteffort: bool = False, now: Optional[int] = None) -> Plan:  # fmt: skip
    """Turn (want, when) pairs into requests. Works on a copy of the quotas, so
    that several requests on one cluster share the daily allowance correctly."""
    now = snap.now if now is None else now
    work = copy.copy(snap)
    work.quotas = copy.deepcopy(snap.quotas)
    waiting = {site: len(snap.waiting_reservations(site, now)) for site in {c.site for c in snap.clusters.values()}}
    plan = Plan()
    for want, when in asks:
        c = work.clusters.get(want.cluster)
        if c is None:
            plan.problems.append(f"unknown cluster: {want.cluster}")
            continue
        try:
            if c.kind == "default" and not besteffort:
                _reserve(work, cfg, c, want, when, now, cfg.split if split is None else split, waiting, plan)
            else:
                _queue(work, cfg, c, want, when, now, True if split is None else split, besteffort, plan)
        except PlanError as e:
            plan.problems.append(str(e))
    return plan


def make_plan(snap: Snapshot, cfg: Config, wants: list[Want], when: When, *, split: Optional[bool] = None,
              besteffort: bool = False, clip: bool = False, now: Optional[int] = None) -> Plan:  # fmt: skip
    """The same `when` for every want (the command line)."""
    when.clip = when.clip or clip
    return make_plans(snap, cfg, [(w, when) for w in merge_wants(wants)], split=split, besteffort=besteffort, now=now)


def slot_still_there(item: Planned, snap: Snapshot, cfg: Config, now: int) -> Optional[str]:
    """A queued job cut to the first slot is worth submitting only while that
    slot is free. Once it is taken, by the user's own previous job for
    instance, the scheduler puts the short job after what follows, where a
    full-length one would start as soon. Returns a problem, or None."""
    req = item.request
    c = snap.clusters.get(req.cluster)
    if c is None:
        return None
    offer = avail.queue_offer(snap, c, avail.slots(now)[0], cfg.besteffort_walltime, now=now, margin=cfg.margin)
    pool = [n for _, n in offer.est if (n.name in req.hosts if req.hosts else n.name not in req.avoid)]
    if len(pool) < req.nodes:
        return f"{req.cluster}: {req.nodes} node{'s' if req.nodes > 1 else ''} asked, {len(pool)} usable now"
    short = avail.estimates(pool, now, req.walltime, offer.queue)[req.nodes - 1][0]
    full = avail.estimates(pool, now, offer.walltime, offer.queue)[req.nodes - 1][0]
    if short < full - 120:
        return None
    return (f"{req.cluster}: the slot this job was cut for is taken. A job of {fmt_dur(req.walltime, exact=True)} would now "
            f"start {fmt_when(short, now)}, no sooner than one of {fmt_dur(offer.walltime)}")  # fmt: skip


def next_on_nodes(snap: Snapshot, job) -> Optional[tuple[int, "avail.Resv"]]:
    """What comes next on the nodes a running job holds: the last second OAR
    leaves before it (its gap kept) and the job that follows, the user's own
    next reservation included. None when nothing follows."""
    r = job.resv
    found = None
    for name in job.nodes:
        node = snap.node(name)
        if node is None:
            continue
        for b in node.busy(snap.now, skip_job=r.job_id):
            if b[0] + node.gap >= r.end - 60 and (found is None or b[0] < found[0]):
                found = (b[0], b[2])
    return found


def extension_reach(snap: Snapshot, job, margin: int) -> tuple[Optional[int], str]:
    """How far a running default-queue job can be extended right now: the
    latest end that the rules allow and that its nodes are free for, or None
    with the reason. The rules alone say too much: what follows on a node stops
    the job there, and a stretch that no longer runs through 19:00 counts in
    the day's quota like any daytime (2026-11-30: a yeti job was said to be
    extendable until the next morning, with the user's own reservation on the
    node at 19:00 and the day's quota used up)."""
    r = job.resv
    now = snap.now
    cname, cores = next(iter(job.clusters.items()))
    quota = snap.quota(cname)
    hist = tuple(job.extensions)
    opts = policy.extension_options(now, r.submitted, r.start, r.end, cores=cores, quota=quota, margin=margin, history=hist)
    best = opts[-1]
    nxt = next_on_nodes(snap, job)
    if nxt is None or best.end <= nxt[0]:
        return (best.end, "") if best.end > r.end + 60 else (None, best.hint)
    cap = nxt[0] - nxt[0] % 60  # a whole minute, OAR's gap before the next job kept
    ends = [o.end for o in opts if r.end + 60 < o.end <= cap]
    v = policy.judge_extension(now, r.submitted, r.start, r.end, cap, cores=cores, quota=quota, cluster=cname, history=hist)
    if cap > r.end + 60 and v.ok:
        ends.append(cap)
    if ends:
        return max(ends), ""
    whose = f"your job {nxt[1].job_id}" if nxt[1].user == snap.me else nxt[1].user
    why = f"its node is taken from {fmt_when(nxt[1].start, now)} by {whose}"
    if cap > r.end + 60 and v.problems:
        why += f", and before that: {v.problems[0].text}"
    return None, why


def finalize(item: Planned, snap: Snapshot, now: int, cfg: Optional[Config] = None) -> Optional[str]:
    """Just before submitting: set the start of a "now" reservation from the
    current clock and check the request once more against the rules as they
    stand at this very moment. A queued job cut to the first slot is checked
    against the platform as it now is (cfg given). Returns a problem, or None."""
    req = item.request
    if not req.is_reservation:
        return slot_still_there(item, snap, cfg, now) if (item.first_slot and cfg is not None) else None
    end = req.start + req.walltime
    if item.floating:
        req.start = ceil_minute(now + LEAD)
        req.walltime = end - req.start
    if req.walltime < avail.MIN_DURATION:
        return f"{req.cluster}: the window has closed"
    if req.start < now:
        return f"{req.cluster}: the start time {fmt_ts(req.start)} has passed"
    # The rules must hold for the time OAR will record as the submission, which we
    # only know to within a few seconds: check for now and for a little earlier.
    v = policy.judge_window(now, req.start, end, cores=item.cores, quota=snap.quota(req.cluster), cluster=req.cluster)
    early = policy.judge_window(now - CLOCK_GUARD, req.start, end, cores=item.cores, quota=snap.quota(req.cluster),
                                cluster=req.cluster)  # fmt: skip
    if v.ok and not early.ok:
        return f"{req.cluster}: too close to the minute this becomes allowed, try again in a few seconds"
    if not v.ok:
        return f"{req.cluster}: " + " · ".join(f.text for f in v.problems)
    lvl = snap.level or policy.level("bronze")
    r6 = policy.judge_reservation(now, req.start, lvl, len(snap.waiting_reservations(req.site, now)), req.site)
    if not r6.ok:
        return f"{req.cluster}: " + r6.problems[0].text
    req.verdict = v.merge(r6)
    return None
