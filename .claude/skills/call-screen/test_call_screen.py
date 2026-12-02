import unittest
import numpy as np, pandas as pd
from call_screen import metrics, score


def bars(close, vol):
    close = np.asarray(close, float)
    return pd.DataFrame({"High": close * 1.01, "Low": close * 0.99, "Close": close, "Volume": vol})


class CallScreenTest(unittest.TestCase):
    def test_score_counts_numpy_bools(self):
        # все пять признаков истинны → 5, а не True (сумма numpy-bool = ИЛИ)
        m = dict(ud=np.float64(1.5), obv=np.bool_(True), cap=np.bool_(True), vs20=np.float64(2.0), hl=np.bool_(True))
        self.assertEqual(score(m), 5)

    def test_capitulation_then_buyers(self):
        # падение, день капитуляции ×3 на −8%, затем рост на растущем объёме
        close = list(np.linspace(100, 80, 77)) + [73.6] + list(np.linspace(75, 90, 8))
        vol = [1e6] * 77 + [3e6] + [2.5e6] * 8
        m = metrics(bars(close, vol))
        self.assertTrue(m["cap"] and m["ud"] >= 1 and m["obv"] and m["vs20"] > 0)
        self.assertGreaterEqual(score(m), 4)

    def test_distribution_scores_low(self):
        # ровное снижение — объём только на падающих днях
        m = metrics(bars(list(np.linspace(100, 70, 86)), [1e6] * 86))
        self.assertTrue(m["ud"] < 1 and not m["obv"] and m["vs20"] < 0)
        self.assertLessEqual(score(m), 1)


if __name__ == "__main__":
    unittest.main()
