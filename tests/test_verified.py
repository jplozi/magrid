"""What the doctor concludes from a site's answer about OAR's gap between jobs."""

import unittest

from magrid import verified


class Gap(unittest.TestCase):
    def test_jobs_back_to_back_confirm_the_record(self):
        self.assertEqual(verified.read_gap("61 26", 60), ("same", 60))
        self.assertEqual(verified.read_gap("121 37\n", 120), ("same", 120))
        self.assertEqual(verified.read_gap("120", 120), ("same", 120))  # a bare number, as the query used to answer

    def test_a_loose_pair_proves_nothing(self):
        # 2026-12-02: luxembourg, where one waiting job sat 179 s behind a running one, was reported as changed
        # to 180 s. The smallest distance seen is the security time only when jobs are back to back
        self.assertEqual(verified.read_gap("179 1", 120), ("unsure", 180))
        self.assertEqual(verified.read_gap("120 2", 60), ("unsure", 120))

    def test_a_real_change(self):
        self.assertEqual(verified.read_gap("61 4", 120), ("changed", 60))  # closer than the record allows
        self.assertEqual(verified.read_gap("181 12", 120), ("changed", 180))  # many jobs lined up further apart
        self.assertEqual(verified.read_gap("", 120), ("none", 0))
        self.assertEqual(verified.read_gap("psql: could not connect", 120), ("none", 0))

    def test_the_query_fits_in_a_quoted_shell_argument(self):
        self.assertNotRegex(verified.OAR_GAP_SQL, r'["$`\\]')


if __name__ == "__main__":
    unittest.main()
