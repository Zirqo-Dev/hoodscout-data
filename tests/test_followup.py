"""followup.py's enrollment, window, batching, rate and crash rules.

Everything runs against a temporary history file and a temporary
data/followup directory; the network is replaced by a fake Client._open and
time.sleep is a no-op, so nothing here calls out or waits.
"""
import gzip
import json
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import followup as F

NOW = datetime(2026, 10, 23, 18, 5, 0, tzinfo=timezone.utc)


def pool(i):
    return "0x" + f"{i:064x}"


def ca(i):
    return "0x" + f"{i:040x}"


@pytest.fixture
def env(tmp_path, monkeypatch):
    hist = tmp_path / "history.jsonl"
    hist.write_text("")
    out = tmp_path / "followup"
    monkeypatch.setattr(F, "HISTORY", str(hist))
    monkeypatch.setattr(F, "FOLLOWUP", str(out))
    monkeypatch.setattr(F.time, "sleep", lambda s: None)
    return hist, out


def write_history(hist, tokens):
    """tokens: {i: (first_seen, n_snapshots)}; one row per 15 min snapshot."""
    rows = []
    for i, (first, n) in tokens.items():
        for k in range(n):
            ts = first + timedelta(minutes=15 * k)
            rows.append({"ts": ts.isoformat(), "ca": ca(i), "main_pool": pool(i),
                         "tier": "SHOULD_NOT_BE_READ"})
    rows.sort(key=lambda r: r["ts"])
    hist.write_text("".join(json.dumps(r) + "\n" for r in rows))


class FakeClient(F.Client):
    """Client with a scripted _open: responses is a list of callables/values."""

    def __init__(self, respond, **kw):
        super().__init__(**kw)
        self.respond = respond
        self.paths = []

    def _open(self, path):
        self.paths.append(path)
        return self.respond(path)


def multi_ok(path):
    if "/pools/multi/" in path:
        addrs = path.split("/multi/")[1].split(",")
        return {"data": [{"attributes": {"address": a, "reserve_in_usd": "1"}}
                         for a in addrs]}
    return {"data": {"attributes": {"ohlcv_list": [[1, 2, 3, 4, 5, 6]]}}}


def http(code):
    return urllib.error.HTTPError("u", code, "x", {}, None)


def meta_files(out):
    return sorted(Path(out).glob("watch/*/*.meta.json"))


# ------------------------------------------------------------------ enroll

def test_three_snapshots_not_enrolled_four_enrolled(env):
    hist, out = env
    first = NOW - timedelta(days=1)
    write_history(hist, {1: (first, 3), 2: (first, 4)})
    enrolled = []
    new = F.enroll(enrolled, F.scan_history(str(hist)), NOW)
    assert [e["ca"] for e in new] == [ca(2)]
    assert new[0] == {"ca": ca(2), "main_pool": pool(2),
                      "first_seen": first.isoformat(), "enrolled_at": NOW.isoformat()}


def test_duplicate_ts_counts_once(env):
    hist, _ = env
    ts = (NOW - timedelta(hours=5)).isoformat()
    rows = [{"ts": ts, "ca": ca(1), "main_pool": pool(1)}] * 4
    hist.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert F.enroll([], F.scan_history(str(hist)), NOW) == []


def test_first_seen_older_than_window_not_enrolled(env):
    hist, _ = env
    write_history(hist, {1: (NOW - timedelta(days=7), 10),
                         2: (NOW - timedelta(days=6, hours=23), 10)})
    assert [e["ca"] for e in F.enroll([], F.scan_history(str(hist)), NOW)] == [ca(2)]


def test_membership_frozen_across_runs(env):
    hist, out = env
    write_history(hist, {1: (NOW - timedelta(days=1), 5)})
    F.run(now=NOW, client=FakeClient(multi_ok))
    before = (out / "enrolled.json").read_text()

    # The token's history changes (earlier rows, a new pool); a new token qualifies.
    rows = [{"ts": (NOW - timedelta(days=2)).isoformat(), "ca": ca(1),
             "main_pool": pool(99)}]
    hist.write_text(hist.read_text() + "".join(json.dumps(r) + "\n" for r in rows))
    first2 = NOW - timedelta(hours=3)
    extra = [{"ts": (first2 + timedelta(minutes=15 * k)).isoformat(),
              "ca": ca(2), "main_pool": pool(2)} for k in range(4)]
    hist.write_text(hist.read_text() + "".join(json.dumps(r) + "\n" for r in extra))
    F.run(now=NOW + timedelta(hours=3), client=FakeClient(multi_ok))

    after = json.loads((out / "enrolled.json").read_text())
    assert after[:1] == json.loads(before)
    assert [e["ca"] for e in after] == [ca(1), ca(2)]


# ------------------------------------------------------------------ window

def test_window_expiry():
    first = NOW - timedelta(days=7)
    e = [{"ca": ca(1), "main_pool": pool(1), "first_seen": first.isoformat()}]
    assert F.active(e, NOW - timedelta(seconds=1)) == e
    assert F.active(e, NOW) == []


def test_batches_of_thirty(env):
    hist, out = env
    write_history(hist, {i: (NOW - timedelta(days=1), 4) for i in range(45)})
    c = FakeClient(multi_ok)
    F.run(now=NOW, client=c)
    multi = [p for p in c.paths if "/multi/" in p]
    assert [len(p.split("/multi/")[1].split(",")) for p in multi] == [30, 15]
    meta = json.loads(meta_files(out)[0].read_text())
    assert meta["pools_requested"] == 45 and meta["pools_returned"] == 45
    with gzip.open(next(Path(out).glob("watch/*/*.jsonl.gz")), "rt") as f:
        rows = [json.loads(l) for l in f]
    assert len(rows) == 45
    assert rows[0]["attributes"] == {"address": rows[0]["pool"], "reserve_in_usd": "1"}


def test_pools_not_returned_recorded(env):
    hist, out = env
    write_history(hist, {1: (NOW - timedelta(days=1), 4), 2: (NOW - timedelta(days=1), 4)})
    c = FakeClient(lambda p: {"data": [{"attributes": {"address": pool(1).upper()}}]})
    F.run(now=NOW, client=c)
    meta = json.loads(meta_files(out)[0].read_text())
    assert meta["pools_returned"] == 1 and meta["pools_not_returned"] == [pool(2)]


# ------------------------------------------------------------------ rate

def test_call_cap(monkeypatch):
    monkeypatch.setattr(F.time, "sleep", lambda s: None)
    c = FakeClient(lambda p: {}, max_calls=3)
    for _ in range(3):
        c.get("/x")
    with pytest.raises(F.Stop):
        c.get("/x")
    assert c.calls == 3 and len(c.paths) == 3


def test_single_429_retry_then_success(monkeypatch):
    sleeps = []
    monkeypatch.setattr(F.time, "sleep", sleeps.append)
    answers = iter([http(429), {"ok": 1}])

    def respond(p):
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a
    c = FakeClient(respond)
    assert c.get("/x") == {"ok": 1}
    assert c.calls == 2 and c.http_429 == 1 and sleeps == [F.RETRY_429_WAITS[0], F.SLEEP_BETWEEN]


def test_fourth_429_stops_the_run(monkeypatch):
    sleeps = []
    monkeypatch.setattr(F.time, "sleep", sleeps.append)

    def respond(p):
        raise http(429)
    c = FakeClient(respond)
    with pytest.raises(F.Stop):
        c.get("/x")
    assert c.calls == 4 and c.http_429 == 4 and c.stop_reason == "http_429"
    assert [s for s in sleeps if s != F.SLEEP_BETWEEN] == [30, 60, 120]
    with pytest.raises(F.Stop):
        c.get("/y")
    assert c.calls == 4


def test_spacing_between_calls(monkeypatch):
    sleeps = []
    monkeypatch.setattr(F.time, "sleep", sleeps.append)
    c = FakeClient(lambda p: {})
    c.get("/a"); c.get("/b"); c.get("/c")
    assert sleeps == [F.SLEEP_BETWEEN] * 2


def test_watch_first_then_backfill_with_what_is_left(env):
    hist, out = env
    # 61 active pools -> 3 watch calls; 10 due backfills; cap of 5 leaves 2.
    tokens = {i: (NOW - timedelta(days=1), 4) for i in range(61)}
    tokens.update({100 + i: (NOW - timedelta(days=8, hours=i), 4) for i in range(10)})
    write_history(hist, tokens)
    enrolled = []
    F.enroll(enrolled, F.scan_history(str(hist)), NOW)
    for i in range(10):    # due tokens were enrolled on an earlier run
        enrolled.append({"ca": ca(100 + i), "main_pool": pool(100 + i),
                         "first_seen": (NOW - timedelta(days=8, hours=i)).isoformat(),
                         "enrolled_at": "earlier"})
    F.save_enrolled(enrolled)
    c = FakeClient(multi_ok, max_calls=5)
    assert F.run(now=NOW, client=c) == 0
    assert sum("/multi/" in p for p in c.paths) == 3
    assert sum("/ohlcv/" in p for p in c.paths) == 2
    meta = json.loads(meta_files(out)[0].read_text())
    assert meta["backfills_done"] == 2 and meta["backfills_pending"] == 8
    assert meta["stopped_early"] is True and meta["stop_reason"] == "call_cap"


# ------------------------------------------------------------------ backfill

def enrolled_due(n):
    return [{"ca": ca(i), "main_pool": pool(i),
             "first_seen": (NOW - timedelta(days=8, hours=i)).isoformat(),
             "enrolled_at": "x"} for i in range(n)]


def test_backfill_due_only_after_window_plus_one_hour(env):
    first = NOW - timedelta(days=7, hours=1)
    e = [{"ca": ca(1), "main_pool": pool(1), "first_seen": first.isoformat()}]
    assert F.due_backfills(e, NOW - timedelta(seconds=1)) == []
    assert F.due_backfills(e, NOW) == e


def test_backfill_oldest_first_capped_at_forty(env):
    hist, out = env
    F.save_enrolled(enrolled_due(44))
    c = FakeClient(multi_ok)
    F.run(now=NOW, client=c)
    ohlcv = [p for p in c.paths if "/ohlcv/" in p]
    assert len(ohlcv) == 40
    # oldest first_seen = largest i
    assert [p.split("/pools/")[1].split("/")[0] for p in ohlcv] == [pool(i) for i in range(43, 3, -1)]
    first = NOW - timedelta(days=8, hours=43)
    before = int((first + timedelta(days=7, hours=1)).timestamp())
    assert ohlcv[0].endswith(f"/ohlcv/hour?limit=200&before_timestamp={before}")
    saved = json.loads((out / "candles" / f"{pool(43)}.json").read_text())
    assert saved["ohlcv_list"] == [[1, 2, 3, 4, 5, 6]] and saved["ca"] == ca(43)
    meta = json.loads(meta_files(out)[0].read_text())
    assert (meta["backfills_done"], meta["backfills_pending"]) == (40, 4)


def test_failed_backfill_retried_next_run_not_in_loop(env):
    hist, out = env
    F.save_enrolled(enrolled_due(1))

    def fail(p):
        raise http(500)
    c = FakeClient(fail)
    F.run(now=NOW, client=c)
    assert len(c.paths) == 1
    assert not (out / "candles").exists()
    c2 = FakeClient(multi_ok)
    F.run(now=NOW + timedelta(hours=3), client=c2)
    assert len(c2.paths) == 1 and (out / "candles" / f"{pool(0)}.json").exists()


def test_existing_candle_file_not_refetched(env):
    hist, out = env
    F.save_enrolled(enrolled_due(1))
    (out / "candles").mkdir(parents=True)
    (out / "candles" / f"{pool(0)}.json").write_text("{}")
    c = FakeClient(multi_ok)
    F.run(now=NOW, client=c)
    assert c.paths == []


# ------------------------------------------------------------------ crash

def test_crash_writes_fetched_rows_and_meta_then_exits_nonzero(env):
    hist, out = env
    write_history(hist, {i: (NOW - timedelta(days=1), 4) for i in range(35)})

    class Crashy(FakeClient):
        def get(self, path):
            if self.calls == 1:
                raise RuntimeError("boom")
            return super().get(path)

    assert F.run(now=NOW, client=Crashy(multi_ok)) == 1
    meta = json.loads(meta_files(out)[0].read_text())
    assert meta["crashed"] == "RuntimeError: boom"
    assert meta["pools_returned"] == 30 and meta["calls"] == 1
    with gzip.open(next(Path(out).glob("watch/*/*.jsonl.gz")), "rt") as f:
        assert sum(1 for _ in f) == 30


def test_dry_run_plan_makes_no_writes(env, monkeypatch):
    hist, out = env
    write_history(hist, {i: (NOW - timedelta(days=1), 4) for i in range(31)})
    monkeypatch.setattr(F.Client, "_open", lambda *a: pytest.fail("network"))
    p = F.plan(now=NOW)
    assert p["newly_enrolled"] == 31 and p["planned_calls"] == 2
    assert not out.exists()


def test_crash_mid_write_keeps_previous_enrolled(env, monkeypatch):
    hist, out = env
    old = enrolled_due(2)
    F.save_enrolled(old)
    before = (out / "enrolled.json").read_bytes()

    real_open = open

    class Torn:
        def __init__(self, f): self.f = f
        def __enter__(self): return self
        def __exit__(self, *a): self.f.close()
        def write(self, data):
            self.f.write(data[:10])
            raise OSError("disk full")

    def torn_open(path, mode="r", *a, **kw):
        f = real_open(path, mode, *a, **kw)
        return Torn(f) if str(path).endswith(".tmp") else f

    monkeypatch.setattr("builtins.open", torn_open)
    with pytest.raises(OSError):
        F.save_enrolled(old + enrolled_due(3)[2:])
    monkeypatch.setattr("builtins.open", real_open)
    assert (out / "enrolled.json").read_bytes() == before
    assert not (out / "enrolled.json.tmp").exists()


# ------------------------------------------------------------------ HS-95 call budget

def enrolment_fixture_bytes(hist, out):
    """enrolled.json bytes after two runs over a mixed fixture: qualifying,
    too few snapshots, too old, no pool, duplicate ts, and a later arrival."""
    first = NOW - timedelta(days=2)
    write_history(hist, {1: (first, 4), 2: (first, 3), 3: (NOW - timedelta(days=8), 6),
                         4: (first + timedelta(hours=5), 9), 5: (first, 4)})
    rows = hist.read_text().splitlines()
    rows += [json.dumps({"ts": first.isoformat(), "ca": ca(6), "main_pool": None})] * 5
    rows += [json.dumps({"ts": first.isoformat(), "ca": ca(7), "main_pool": pool(7)})] * 4
    hist.write_text("".join(r + "\n" for r in rows))
    F.run(now=NOW, client=FakeClient(multi_ok))
    with open(hist, "a") as f:
        for k in range(4):
            f.write(json.dumps({"ts": (NOW + timedelta(minutes=15 * k)).isoformat(),
                                "ca": ca(8), "main_pool": pool(8)}) + "\n")
    F.run(now=NOW + timedelta(hours=3), client=FakeClient(multi_ok))
    return (Path(out) / "enrolled.json").read_bytes()


ENROLMENT_SHA256 = "891e42aff3ea5e861dc768736b3412d742ed25fa750aed11519a788e23db7abe"  # pre-HS-95-budget code


def test_enrolment_output_byte_identical(env):
    import hashlib
    hist, out = env
    data = enrolment_fixture_bytes(hist, out)
    assert hashlib.sha256(data).hexdigest() == ENROLMENT_SHA256


def multi_pools(c):
    return [p.split("/multi/")[1].split(",") for p in c.paths if "/multi/" in p]


def write_prev_meta(out, when, not_returned=None, raw=None):
    d = Path(out) / "watch" / when.strftime("%Y-%m-%d")
    d.mkdir(parents=True, exist_ok=True)
    f = d / (when.strftime("%H%M%S") + ".meta.json")
    f.write_text(raw if raw is not None else json.dumps({"pools_not_returned": not_returned}))


def test_437_pools_make_15_calls_of_at_most_30(env):
    hist, out = env
    write_history(hist, {i: (NOW - timedelta(days=1), 4) for i in range(437)})
    c = FakeClient(multi_ok)
    F.run(now=NOW, client=c)
    sizes = [len(b) for b in multi_pools(c)]
    assert len(sizes) == 15 and max(sizes) <= 30 and sum(sizes) == 437
    assert F.plan(now=NOW)["planned_calls"] == 15


def test_spacing_is_twelve_seconds(monkeypatch):
    sleeps = []
    monkeypatch.setattr(F.time, "sleep", sleeps.append)
    c = FakeClient(lambda p: {})
    c.get("/a"); c.get("/b")
    assert F.SLEEP_BETWEEN == 12 and sleeps == [12]
    assert F.MAX_CALLS == 90 and F.WATCH_CALLS == 50 and F.MAX_BACKFILLS == 40
    assert F.RETRY_429_WAITS == (30, 60, 120)
    assert F.HTTP_TIMEOUT == 30 and F.TIME_BUDGET == 1440 and F.LAST_CALL_START == 1410


def test_previous_not_returned_pools_come_first(env):
    hist, out = env
    write_history(hist, {i: (NOW - timedelta(days=1), 4) for i in range(70)})
    write_prev_meta(out, NOW - timedelta(hours=6), [pool(1)])            # older: ignored
    write_prev_meta(out, NOW - timedelta(hours=3), [pool(65), pool(40), "0xgone", pool(69)])
    c = FakeClient(multi_ok)
    F.run(now=NOW, client=c)
    order = [p for b in multi_pools(c) for p in b]
    assert order[:3] == [pool(40), pool(65), pool(69)]
    assert order[3:] == [pool(i) for i in range(70) if i not in (40, 65, 69)]
    meta = json.loads(meta_files(out)[-1].read_text())
    assert meta["carried_over"] == 3 and meta["pools_requested"] == 70


@pytest.mark.parametrize("raw", [None, "{not json", '{"pools_not_returned": 7}', "[]", ""])
def test_missing_or_corrupt_previous_sidecar_falls_back(env, raw):
    hist, out = env
    write_history(hist, {i: (NOW - timedelta(days=1), 4) for i in range(35)})
    if raw is not None:
        write_prev_meta(out, NOW - timedelta(hours=3), raw=raw)
    c = FakeClient(multi_ok)
    assert F.run(now=NOW, client=c) == 0
    assert [p for b in multi_pools(c) for p in b] == [pool(i) for i in range(35)]
    meta = json.loads(meta_files(out)[-1].read_text())
    assert meta["carried_over"] == 0 and meta["crashed"] is None


def test_fourth_429_still_stops_the_watch(env):
    hist, out = env
    write_history(hist, {i: (NOW - timedelta(days=1), 4) for i in range(90)})
    write_prev_meta(out, NOW - timedelta(hours=3), [pool(89)])
    answers = iter([None] + [http(429)] * 4)

    def respond(p):
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return multi_ok(p)
    c = FakeClient(respond)
    F.run(now=NOW, client=c)
    meta = json.loads(meta_files(out)[-1].read_text())
    assert c.calls == 5 and meta["http_429"] == 4 and meta["stopped_early"] is True
    assert meta["stop_reason"] == "http_429"
    assert meta["pools_returned"] == 30 and multi_pools(c)[0][0] == pool(89)
    assert len(meta["pools_not_returned"]) == 60


def test_backfills_get_forty_calls_whatever_the_watch_left(env):
    hist, out = env
    tokens = {i: (NOW - timedelta(days=1), 4) for i in range(437)}
    write_history(hist, tokens)
    enrolled = []
    F.enroll(enrolled, F.scan_history(str(hist)), NOW)
    enrolled += [{"ca": ca(1000 + i), "main_pool": pool(1000 + i),
                  "first_seen": (NOW - timedelta(days=8, hours=i)).isoformat(),
                  "enrolled_at": "earlier"} for i in range(31)]
    F.save_enrolled(enrolled)
    c = FakeClient(multi_ok)
    F.run(now=NOW, client=c)
    assert sum("/multi/" in p for p in c.paths) == 15
    assert sum("/ohlcv/" in p for p in c.paths) == 31         # all due, <= 40
    meta = json.loads(meta_files(out)[-1].read_text())
    assert meta["backfills_done"] == 31 and meta["backfills_pending"] == 0
    # 35 watch calls of budget unused: backfills still get at most 40.
    enrolled = json.loads((out / "enrolled.json").read_text())
    enrolled += [{"ca": ca(2000 + i), "main_pool": pool(2000 + i),
                  "first_seen": (NOW - timedelta(days=8, hours=i)).isoformat(),
                  "enrolled_at": "earlier"} for i in range(60)]
    F.save_enrolled(enrolled)
    c2 = FakeClient(multi_ok)
    F.run(now=NOW + timedelta(hours=3), client=c2)
    assert sum("/ohlcv/" in p for p in c2.paths) == 40


# ------------------------------------------------------------------ v2 budget (HS-95)

class FakeClock:
    """Monotonic clock that time.sleep and slow calls advance."""

    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def enroll_active(hist, n):
    write_history(hist, {i: (NOW - timedelta(days=1), 4) for i in range(n)})


def add_due(out, n, base=100000):
    enrolled = json.loads((out / "enrolled.json").read_text()) \
        if (out / "enrolled.json").exists() else []
    enrolled += [{"ca": ca(base + i), "main_pool": pool(base + i),
                  "first_seen": (NOW - timedelta(days=8, minutes=i)).isoformat(),
                  "enrolled_at": "earlier"} for i in range(n)]
    F.save_enrolled(enrolled)


def last_meta(out):
    return json.loads(meta_files(out)[-1].read_text())


def test_backoff_30_60_120_then_stop_on_fourth_429(monkeypatch):
    sleeps = []
    monkeypatch.setattr(F.time, "sleep", sleeps.append)
    answers = iter([{"a": 1}, http(429), http(429), http(429), {"b": 2},
                    http(429)])

    def respond(p):
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a
    c = FakeClient(respond)
    assert c.get("/1") == {"a": 1}
    assert c.get("/2") == {"b": 2}                 # same request, retried 3 times
    assert c.paths[1:5] == ["/2"] * 4
    assert sleeps == [12, 30, 12, 60, 12, 120, 12]
    with pytest.raises(F.Stop):
        c.get("/3")
    assert c.calls == 6 and c.http_429 == 4 and c.stop_reason == "http_429"


def test_2000_pools_watch_capped_at_50_then_backfills_run(env):
    hist, out = env
    enroll_active(hist, 2000)
    F.enroll(enrolled := [], F.scan_history(str(hist)), NOW)
    F.save_enrolled(enrolled)
    add_due(out, 45)
    assert F.plan(now=NOW)["planned_calls"] == 90          # 50 watch + 40 backfill
    c = FakeClient(multi_ok)
    assert F.run(now=NOW, client=c) == 0
    assert sum("/multi/" in p for p in c.paths) == 50
    assert sum("/ohlcv/" in p for p in c.paths) == 40
    m = last_meta(out)
    assert (m["watch_calls_planned"], m["watch_calls_made"], m["backfill_calls_made"]) == (50, 50, 40)
    assert m["calls"] == 90 and m["pools_returned"] == 1500
    assert len(m["pools_not_returned"]) == 500
    assert m["stop_reason"] == "watch_budget" and m["stopped_early"] is True
    assert m["backfills_pending"] == 5


def test_fourth_429_during_watch_means_zero_backfill_calls(env):
    hist, out = env
    enroll_active(hist, 300)
    F.enroll(enrolled := [], F.scan_history(str(hist)), NOW)
    F.save_enrolled(enrolled)
    add_due(out, 10)
    answers = iter([None, None] + [http(429)] * 4)

    def respond(p):
        a = next(answers, None)
        if isinstance(a, Exception):
            raise a
        return multi_ok(p)
    c = FakeClient(respond)
    F.run(now=NOW, client=c)
    assert not any("/ohlcv/" in p for p in c.paths)
    m = last_meta(out)
    assert m["stop_reason"] == "http_429" and m["backfill_calls_made"] == 0
    assert m["watch_calls_made"] == 6 and m["http_429"] == 4


def test_time_budget_stops_new_calls(env, monkeypatch):
    hist, out = env
    enroll_active(hist, 600)                      # 20 watch calls
    F.enroll(enrolled := [], F.scan_history(str(hist)), NOW)
    F.save_enrolled(enrolled)
    add_due(out, 40)
    clock = FakeClock()
    monkeypatch.setattr(F.time, "sleep", clock.sleep)
    starts = []

    def respond(p):
        starts.append(clock() - c.t0)
        clock.sleep(20)                            # slow but successful call
        return multi_ok(p)
    c = FakeClient(respond, clock=clock)
    F.run(now=NOW, client=c)
    m = last_meta(out)
    assert m["stop_reason"] == "time_budget" and m["stopped_early"] is True
    assert max(starts) <= F.LAST_CALL_START
    assert max(starts) + 12 + 20 > F.LAST_CALL_START   # stopped by time, not by count
    assert m["calls"] < 60 and m["backfill_calls_made"] > 0


def test_headroom_against_job_timeout():
    yml = (Path(F.ROOT) / ".github" / "workflows" / "followup.yml").read_text()
    minutes = [int(l.split(":")[1]) for l in yml.splitlines()
               if l.strip().startswith("timeout-minutes:")]
    assert minutes == [30]
    assert F.TIME_BUDGET + 300 < minutes[0] * 60
    assert F.LAST_CALL_START + F.HTTP_TIMEOUT == F.TIME_BUDGET


def test_time_budget_not_call_arithmetic_bounds_all_timeouts(env, monkeypatch):
    hist, out = env
    enroll_active(hist, 2000)
    F.enroll(enrolled := [], F.scan_history(str(hist)), NOW)
    F.save_enrolled(enrolled)
    add_due(out, 40)
    clock = FakeClock()
    monkeypatch.setattr(F.time, "sleep", clock.sleep)

    def respond(p):
        clock.sleep(F.HTTP_TIMEOUT)
        raise TimeoutError("timed out")
    c = FakeClient(respond, clock=clock)
    assert F.run(now=NOW, client=c) == 0
    by_count = F.MAX_CALLS * F.HTTP_TIMEOUT + (F.MAX_CALLS - 1) * F.SLEEP_BETWEEN
    assert by_count > F.TIME_BUDGET                # call arithmetic alone would overrun
    m = last_meta(out)
    assert m["stop_reason"] == "time_budget" and m["calls"] < F.MAX_CALLS
    assert clock() - c.t0 <= F.TIME_BUDGET
    assert m["errors"] == m["calls"]


def test_backfill_limit_with_pending_is_not_a_stop(env):
    hist, out = env
    enroll_active(hist, 100)                      # 4 watch calls, inside 50
    F.enroll(enrolled := [], F.scan_history(str(hist)), NOW)
    F.save_enrolled(enrolled)
    add_due(out, 55)
    c = FakeClient(multi_ok)
    F.run(now=NOW, client=c)
    m = last_meta(out)
    assert m["watch_calls_made"] == 4 and m["backfill_calls_made"] == 40
    assert m["stopped_early"] is False and m["stop_reason"] is None
    assert m["backfills_pending"] == 15


OLD_META_KEYS = ["run_ts", "enrolled_total", "active_in_window", "newly_enrolled",
                 "calls", "http_429", "errors", "pools_requested", "pools_returned",
                 "pools_not_returned", "carried_over", "backfills_done",
                 "backfills_failed", "backfills_pending", "stopped_early",
                 "crashed", "runtime_s"]
NEW_META_KEYS = ["watch_calls_planned", "watch_calls_made", "backfill_calls_made",
                 "stop_reason"]


def test_every_existing_meta_key_still_present(env):
    hist, out = env
    enroll_active(hist, 5)
    F.run(now=NOW, client=FakeClient(multi_ok))
    m = last_meta(out)
    assert list(m) == OLD_META_KEYS + NEW_META_KEYS
    assert m["run_ts"] == NOW.isoformat()


@pytest.mark.parametrize("backfill_429", [False, True])
def test_full_watch_then_forty_backfills_keeps_watch_budget(env, backfill_429):
    """50 watch + 40 backfill calls end exactly on the 90 cap: the reason is
    the watch budget, never call_cap. With a 429 inside the backfill, the
    retry uses one of the 40 calls and the next attempt meets the limit at 90."""
    hist, out = env
    enroll_active(hist, 2000)
    F.enroll(enrolled := [], F.scan_history(str(hist)), NOW)
    F.save_enrolled(enrolled)
    add_due(out, 60)
    hit = []

    def respond(p):
        if backfill_429 and "/ohlcv/" in p and not hit:
            hit.append(p)
            raise http(429)
        return multi_ok(p)
    c = FakeClient(respond)
    F.run(now=NOW, client=c)
    m = last_meta(out)
    assert (m["watch_calls_made"], m["backfill_calls_made"], m["calls"]) == (50, 40, 90)
    assert m["stop_reason"] == "watch_budget" and m["stopped_early"] is True
    assert m["backfills_pending"] > 0 and not c.halted
    assert m["backfills_done"] == (39 if backfill_429 else 40)
