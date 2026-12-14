"""1.1.4: index jobs rotate least-recently-asked first, so each prompt/engine is re-checked evenly."""
import random

from sn47im.config import Config
from sn47im.jobs import JobFactory, Scheduler

ROWS = [{"prompt": f"best tool {i}", "industry": "x", "location": "US", "language": "en",
         "candidates": [{"name": "A", "domain": "a.com", "aliases": []}]} for i in range(5)]


def _answer_only() -> Config:
    c = Config()
    c.CANARY_RATE = 0.0
    c.shares = lambda: {"answer": 1.0}
    return c


def test_full_rotation_before_any_repeat():
    f = JobFactory(ROWS, engine_ids=["chatgpt", "claude"], cfg=_answer_only(), rng=random.Random(1))
    keys = [j.sched_key for j in f.make(10)]
    assert len(set(keys)) == 10            # 5 prompts x 2 engines, each once
    again = {j.sched_key for j in f.make(10)}
    assert again == set(keys)              # next cycle covers the same set again


def test_sched_key_is_hidden_from_miners():
    f = JobFactory(ROWS, engine_ids=["chatgpt"], cfg=_answer_only(), rng=random.Random(2))
    job = f.make(1)[0]
    assert job.sched_key and "sched_key" not in job.public().model_dump()


def test_schedule_persists(tmp_path):
    p = str(tmp_path / "schedule.json")
    s = Scheduler(p, random.Random(3))
    for _ in range(Scheduler.SAVE_EVERY):
        s.pick(["a", "b"])
    s2 = Scheduler(p, random.Random(4))
    assert set(s2.last) == {"a", "b"}
    s.mark("a")
    s.save()
    assert Scheduler(p).pick(["a", "b"]) == "b"
