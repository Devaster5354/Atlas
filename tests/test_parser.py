from parser import parse_data, parse_line


def test_valid_line_with_monitor_timestamp():
    d = parse_line("12:03:51.385 -> DATA:23.23,968.80,2127,41.49,10.00,1004.00,376.85,0")
    assert d["temp"] == 23.23 and d["aq"] == 2127 and d["cond"] == 0
    assert abs(d["clock_s"] - (12 * 3600 + 3 * 60 + 51.385)) < 1e-6


def test_rejects_garbage():
    assert parse_data("1,2,3") is None
    assert parse_data("a,b,c,d,e,f,g,h") is None
    assert parse_data("nan,1,2,3,4,5,6,7") is None
    assert parse_line("  -> Local: 23.23 C") is None
    assert parse_line("WiFi Connected Successfully") is None
