import csv

from storage import Store
from twin import AtlasTwin


def test_roundtrip_and_export(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    tw = AtlasTwin()
    for i in range(5):
        r = tw.update({"temp": 23 + i * 0.01, "pressure": 968.8, "aq": 2100, "ext_temp": 41.5, "ext_hum": 10,
                       "ext_press": 1004, "ts": 1.7e9 + 2 * i})
        st.insert(r)
    assert st.count() == 5
    rows = st.recent(3)
    assert len(rows) == 3 and rows[-1]["regime"] == "COOLED" and isinstance(rows[0]["flags"], list)
    n = st.export_csv(str(tmp_path / "o.csv"))
    assert n == 5
    assert next(csv.reader(open(tmp_path / "o.csv")))[0] == "ts"
    st.close()


def test_insert_many_fills_a_missing_timestamp(tmp_path):
    st = Store(str(tmp_path / "m.db"))
    st.insert_many([{"temp": 23.0, "flags": []}, {"temp": 24.0, "ts": 5.0, "flags": ["X"]}])
    rows = st.recent(5)
    assert rows[0]["ts"] is not None and rows[1]["ts"] == 5.0 and rows[1]["flags"] == ["X"]
    st.close()
