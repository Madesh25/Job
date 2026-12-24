"""AUTO-MON-03 B (16 Dec): during the DEV autopilot watch no laptop runs the bot, yet each
batch asked "Is your laptop on?" and waited up to 15 minutes. Notion Config apply.worker =
cloud lets Cloud Run fill the queue at once."""

from test_apply_queue import NOW, make_desk

from jobengine.apply import queue
from jobengine.config_store import ConfigRow, ConfigStore


def test_cloud_worker_fills_at_once_without_the_question():
    d = make_desk(webhook=True)
    base = d.deps.config()
    config = ConfigStore(dict(base._rows) | {
        queue.WORKER_KEY: ConfigRow(key=queue.WORKER_KEY, value="cloud")})
    d.deps.config = lambda: config
    [head] = d.autoapply_command("")
    assert ("4 waiting: Cloud Run, 1 form every 15 minutes (about 1 h for these) (Config "
            "apply.worker = cloud).") in head.text  # AUTO-MON-04
    replies = d.autoapply_tick()
    assert replies and not any("Is your laptop on?" in r.text for r in replies)
    assert all(r.text.startswith("dry run ") for r in replies)


def test_without_the_switch_the_laptop_is_asked_first():
    d = make_desk(webhook=True)
    d.autoapply_command("")
    [ask] = d.autoapply_tick()
    assert ask.text.startswith("💻 Is your laptop on?")


def test_the_switch_values():
    state_items = {"items": [{"job": "a", "state": "waiting"}]}

    class State(dict):
        def set(self, key, value):
            self[key] = value

    state = State({queue.KEY: state_items})
    assert queue.cloud_decision(state, NOW, {queue.WORKER_KEY: "Cloud "}) == "cloud"
    assert queue.cloud_decision(state, NOW, {queue.WORKER_KEY: "laptop"}) == "ask"
    assert queue.cloud_decision(state, NOW, {}) == "ask"
    assert queue.cloud_decision(state, NOW) == "ask"
    assert queue.cloud_only({queue.WORKER_KEY: "cloud"})
