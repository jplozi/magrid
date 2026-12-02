"""What the rules in this version of magrid were checked against.

"magrid doctor" compares these fingerprints with the live platform. A
difference does not mean magrid is wrong, it means the Grid'5000 side changed
since the rules were last read, and that policy.py and checker.py should be
read again against the new version (docs/rules.md says how).
"""

VERIFIED_ON = "2026-10-05"

# The script that produces the weekly "usage has been violating the Usage Policy" e-mail.
CHECKER_PACKAGE = "usagepolicycheck 4.4.6"
CHECKER_PATH = "/usr/lib/ruby/vendor_ruby/usagepolicychecker/usagepolicychecker.rb"
CHECKER_SHA256 = "b6f48877db301e8c3fda996a7d346759cb33a8ca606e8cc13d6fda2b3cdd061c"

# https://www.grid5000.fr/w/Grid5000:UsagePolicy
WIKI_URL = "https://www.grid5000.fr/w/Grid5000:UsagePolicy"
# Revision 109283 (16 September 2026) is the one the rules were read from. Revision 109471, read against it on
# 2026-12-02, changes one sentence on flashing firmware ("A special permission is required / may be granted") and
# nothing about reservations, quotas or the day and night rules.
WIKI_REVISION = 109471

# md5 over the enabled OAR admission rules of each site, in order. Four
# variants exist, all read: they differ in the cap on waiting jobs, in the
# presence of the abaca rule, and in the encoding of one comment.
ADMISSION_RULES = {
    "ce33e22a9e159bc88eb4ee72013141b3": "sites with abaca clusters (grenoble, lille, rennes, sophia)",
    "12ca88439ab9baf317ecbe33de99a926": "nancy (150 waiting jobs instead of 100)",
    "4f219b6edd8eb1d9de9dc3b10a8e25c0": "sites without abaca clusters (luxembourg, lyon, nantes, strasbourg, toulouse)",
    "6fc72f7ff696f35e04fc5934e478ad78": "louvain (same as the previous one, one comment encoded differently)",
}
ADMISSION_RULES_SQL = (
    "select md5(string_agg(rule, chr(10) order by priority, id)) from admission_rules where enabled = 'YES'"
)

# OAR leaves SCHEDULER_JOB_SECURITY_TIME between two jobs on a resource, and its
# timeline counts whole seconds inclusively, so the next job may start that many
# seconds plus one after the previous one ends ("This reservation could run at
# 2026-11-03 12:50:01" at luxembourg for a job ending at 12:48:00). Measured on
# 2026-11-03 from each site's scheduler predictions, as the smallest distance
# between the end of a running job and the start of the waiting job that follows
# it on the same resources: 60 s at grenoble and nancy, 120 s at lille,
# luxembourg, lyon, nantes, rennes and sophia. louvain, strasbourg and toulouse
# had no waiting job to measure, so the common value is assumed there.
OAR_SECURITY_TIME = {"grenoble": 60, "nancy": 60, "lille": 120, "luxembourg": 120, "lyon": 120, "nantes": 120,
                     "rennes": 120, "sophia": 120}  # fmt: skip
OAR_SECURITY_DEFAULT = 120
# The smallest such distance at this moment, and the number of waiting jobs that sit at it. It is the
# security time only when two jobs are back to back: with nothing queued right behind a running job, the
# smallest distance seen is larger and proves nothing (2026-12-02: 179 s at luxembourg, on one pair).
# Read from the tables OAR copies at the end of each scheduling pass (_visu). The working tables are
# emptied and refilled queue by queue during a pass, and a reading in the middle of one misses jobs: nancy
# read 120 s on 2026-12-02 while 23 waiting jobs sat 61 s behind a running one.
OAR_GAP_SQL = (
    "select gap || ' ' || pairs from (select p.start_time - (r.start_time + m.moldable_walltime) as gap,"
    " count(distinct p.moldable_job_id) as pairs from gantt_jobs_predictions_visu p"
    " join gantt_jobs_resources_visu gr on gr.moldable_job_id = p.moldable_job_id"
    " join assigned_resources ar on ar.resource_id = gr.resource_id"
    " join jobs r on r.assigned_moldable_job = ar.moldable_job_id and r.state = 'Running'"
    " join moldable_job_descriptions m on m.moldable_id = r.assigned_moldable_job"
    " where p.start_time - (r.start_time + m.moldable_walltime) between 30 and 600"
    " group by 1 order by 1 limit 1) x"
)
OAR_GAP_PAIRS = 3  # a longer gap is believed only when at least this many waiting jobs sit exactly at it


def read_gap(answer: str, known: int) -> tuple[str, int]:
    """What a site's answer to OAR_GAP_SQL says about its security time, against
    the value on record: ("same", s), ("changed", s), ("unsure", s) when the
    closest pair is further apart than the record on too few jobs to conclude,
    or ("none", 0) when there is nothing to measure."""
    words = answer.split()
    if not words or not words[0].isdigit():
        return "none", 0
    seen = round(int(words[0]) / 60) * 60  # predictions of queued jobs sit 0 or 1 s before the second OAR counts
    pairs = int(words[1]) if len(words) > 1 and words[1].isdigit() else 1
    if seen == known:
        return "same", seen
    if seen < known or pairs >= OAR_GAP_PAIRS:  # closer than the record allows, or many jobs lined up further apart
        return "changed", seen
    return "unsure", seen


def oar_security_time(site: str) -> int:
    return OAR_SECURITY_TIME.get(site, OAR_SECURITY_DEFAULT)


def oar_gap(site: str) -> int:
    """Seconds to keep on each side of a job at a site: the security time, plus the second OAR counts."""
    return oar_security_time(site) + 1
