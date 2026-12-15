import pandas as pd
from intraday_flow import vwap, updown, split, pct

idx = pd.DatetimeIndex(["2026-12-14 15:59", "2026-12-14 16:30", "2026-12-15 09:30", "2026-12-15 09:31", "2026-12-15 09:32"],
                       tz="America/New_York")


def test_vwap_updown():
    p = pd.Series([10.0, 11.0, 10.5])
    v = pd.Series([100, 300, 100])
    assert abs(vwap(p, v) - (1000 + 3300 + 1050) / 500) < 1e-9
    assert updown(p, v) == 3.0          # 300 на росте / 100 на падении


def test_split_prev_close_is_session_and_zero_bar_dropped():
    close = pd.DataFrame({"AVGO": [100.0, 105.0, 101.0, 102.0, 999.0]}, index=idx)
    vol = pd.DataFrame({"AVGO": [10, 5, 10, 10, 0]}, index=idx)
    c, v, pc = split(close, vol, "AVGO")
    assert pc == 100.0                  # 16:30 (после закрытия) не закрытие сессии
    assert list(c) == [101.0, 102.0]    # бар 09:32 с нулевым объёмом выброшен
    assert round(pct(c.iloc[-1], pc), 2) == 2.0


def test_macro_prev_is_last_bar():
    close = pd.DataFrame({"DX-Y.NYB": [105.0, 105.5, 106.0, 106.1, 106.2]}, index=idx)
    vol = pd.DataFrame({"DX-Y.NYB": [0, 0, 0, 0, 0]}, index=idx)
    c, v, pc = split(close, vol, "DX-Y.NYB")
    assert pc == 105.5 and len(c) == 3  # круглосуточный: прошлый = последний бар, нули не режем


if __name__ == "__main__":
    for f in (test_vwap_updown, test_split_prev_close_is_session_and_zero_bar_dropped, test_macro_prev_is_last_bar):
        f(); print("ok", f.__name__)
