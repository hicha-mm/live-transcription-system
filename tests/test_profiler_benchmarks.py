import unittest

from tools.benchmark_asr import accuracy_metrics, normalize_text
from tools.hardware_profiler import count_cpu_list, parse_size_bytes


class HardwareProfilerTests(unittest.TestCase):
    def test_parse_size_bytes(self):
        self.assertEqual(parse_size_bytes("4096"), 4096)
        self.assertIsNone(parse_size_bytes("max"))
        self.assertIsNone(parse_size_bytes(None))
        self.assertIsNone(parse_size_bytes("not-a-number"))

    def test_count_cpu_list(self):
        self.assertEqual(count_cpu_list("0-3,5,7-8"), 7)
        self.assertEqual(count_cpu_list("2"), 1)
        self.assertIsNone(count_cpu_list(""))
        self.assertIsNone(count_cpu_list("bad"))

    def test_text_normalization(self):
        self.assertEqual(normalize_text("Bonjour,   MONDE !"), "bonjour monde")

    def test_accuracy_metrics_exact_match(self):
        result = accuracy_metrics("Bonjour monde.", "bonjour monde")
        self.assertEqual(result["wer"], 0.0)
        self.assertEqual(result["cer"], 0.0)

    def test_accuracy_metrics_detects_error(self):
        result = accuracy_metrics("bonjour mon ami", "bonjour monde")
        self.assertGreater(result["wer"], 0.0)
        self.assertGreater(result["cer"], 0.0)


if __name__ == "__main__":
    unittest.main()
