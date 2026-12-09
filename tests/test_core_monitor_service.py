"""core.monitor_service 底座测试（第1批补齐 · core 段）。

覆盖范围：
- ResidentCommentMonitor.__init__ / _state / snapshot / _update
- ResidentCommentMonitor.start / enable / pause / stop / shutdown
- ResidentCommentMonitor._cookie_loop / _monitor_loop / _collect_targets
- ResidentCommentMonitor 的 watch 常驻 task（默认关闭 · 单实例守卫 · shutdown 真停 · 惰性装配 · 运行时启停）

测试策略：
- 状态持久化使用 tmp_path 下真实 SQLite（MonitorState 表），不 Mock session。
- ``_monitor_loop`` / ``_cookie_loop`` 都是 ``while not stop_event`` 长循环：
  测试必须"同时替换时钟/睡眠 + 主动置位 stop_event"，否则协程不退出就是死循环。
  这里用 shim 把 ``asyncio.sleep`` 换成"记录延迟并置位 stop_event"，并叠加
  外层 ``asyncio.wait_for`` 双保险。
- 触发 logger 的分支用记录型 logger 替身，避免真实文件日志初始化。
"""
from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace

import pytest

from core.database import DatabaseManager, MonitorState


monitor_module = importlib.import_module("core.monitor_service")
ResidentCommentMonitor = monitor_module.ResidentCommentMonitor


# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------


class _RecordingLogger:
    """记录日志调用的替身，避免测试触发真实文件日志初始化。"""

    def __init__(self) -> None:
        """初始化调用记录容器。"""
        self.calls = []

    def _record(self, level: str, *args, **kwargs) -> None:
        """保存级别与参数。"""
        self.calls.append((level, args, kwargs))

    def debug(self, *args, **kwargs):
        """记录 debug。"""
        self._record("debug", *args, **kwargs)

    def info(self, *args, **kwargs):
        """记录 info。"""
        self._record("info", *args, **kwargs)

    def warning(self, *args, **kwargs):
        """记录 warning。"""
        self._record("warning", *args, **kwargs)

    def error(self, *args, **kwargs):
        """记录 error。"""
        self._record("error", *args, **kwargs)

    def exception(self, *args, **kwargs):
        """记录 exception。"""
        self._record("exception", *args, **kwargs)


class _FakeConfig:
    """记录配置读取与定点保存的替身。"""

    def __init__(self, values: dict | None = None) -> None:
        """保存预置配置项。"""
        self._values = values or {}
        self.saved = []

    def get(self, key, default=None):
        """返回预置值或默认值。"""
        return self._values.get(key, default)

    def set_and_save_override_aware(self, key, value):
        """记录定点保存并更新内存值。"""
        self.saved.append((key, value))
        self._values[key] = value


@pytest.fixture(autouse=True)
def quiet_logger(monkeypatch):
    """把 monitor 模块 logger 换成记录型替身。"""
    fake = _RecordingLogger()
    monkeypatch.setattr(monitor_module, "logger", fake)
    return fake


@pytest.fixture()
def db(tmp_path, monkeypatch):
    """把 monitor 模块 get_session 指向 tmp_path 下的真实 SQLite。"""
    manager = DatabaseManager(str(tmp_path / "monitor.db"))
    monkeypatch.setattr(monitor_module, "get_session", manager.get_session)
    return manager


def _read_state(manager):
    """从真实库读取单例监控状态行。"""
    session = manager.get_session()
    try:
        return session.query(MonitorState).filter_by(name="comment_monitor").first()
    finally:
        session.close()


# ---------------------------------------------------------------------------
# 初始化 / 状态读写
# ---------------------------------------------------------------------------


def test_init_sets_factory_and_empty_tasks():
    """构造函数记录工厂、空任务与未置位的停止事件。"""
    monitor = ResidentCommentMonitor(monitor_factory=lambda: "M", config=_FakeConfig())
    assert monitor.monitor_factory() == "M"
    assert monitor.monitor_task is None
    assert monitor.cookie_task is None
    assert isinstance(monitor.stop_event, asyncio.Event)
    assert monitor.stop_event.is_set() is False


def test_snapshot_creates_singleton_state(db):
    """首次 snapshot 建单例状态行，字段为默认停止态。"""
    monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())
    snap = monitor.snapshot()
    assert snap["enabled"] is False
    assert snap["paused"] is False
    assert snap["status"] == "stopped"
    assert snap["target_bvids"] == []
    assert snap["last_collect_at"] is None
    assert snap["total_collected"] == 0
    assert snap["last_error"] is None
    assert snap["consecutive_failures"] == 0
    assert snap["task_running"] is False
    assert snap["cookie_task_running"] is False

    monitor.snapshot()  # 幂等：不应产生第二行
    session = db.get_session()
    try:
        assert session.query(MonitorState).count() == 1
    finally:
        session.close()


def test_snapshot_returns_error_dict_when_state_read_fails(db, monkeypatch):
    """状态读取异常时 snapshot 返回带 error 的降级字典，不抛出。"""
    monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())

    def _boom(session):
        """模拟状态读取失败。"""
        raise RuntimeError("boom")

    monkeypatch.setattr(monitor, "_state", _boom)
    result = monitor.snapshot()
    assert result["enabled"] is False
    assert result["status"] == "stopped"
    assert "boom" in result["error"]


def test_update_persists_values(db):
    """_update 写入的字段可被 snapshot 读回。"""
    monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())
    monitor._update(
        enabled=True,
        paused=True,
        status="paused",
        target_bvids=["BV1"],
        total_collected=5,
    )
    snap = monitor.snapshot()
    assert snap["enabled"] is True
    assert snap["paused"] is True
    assert snap["status"] == "paused"
    assert snap["target_bvids"] == ["BV1"]
    assert snap["total_collected"] == 5


def test_update_rolls_back_on_commit_failure(monkeypatch):
    """提交失败时回滚并关闭会话，不向调用方抛出。"""

    class _FailingSession:
        """commit 必然失败、记录 rollback/close 的会话替身。"""

        def __init__(self) -> None:
            """初始化计数。"""
            self.rollback_calls = 0
            self.close_calls = 0

        def commit(self):
            """模拟提交失败。"""
            raise RuntimeError("commit boom")

        def rollback(self):
            """累加回滚次数。"""
            self.rollback_calls += 1

        def close(self):
            """累加关闭次数。"""
            self.close_calls += 1

    monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())
    failing = _FailingSession()
    monkeypatch.setattr(monitor_module, "get_session", lambda: failing)
    monkeypatch.setattr(monitor, "_state", lambda session: SimpleNamespace())

    monitor._update(status="x")  # 不应抛出
    assert failing.rollback_calls == 1
    assert failing.close_calls == 1


# ---------------------------------------------------------------------------
# 启停控制
# ---------------------------------------------------------------------------


def test_enable_pause_stop_transitions(db, monkeypatch):
    """enable 规范化目标并建任务，pause/stop 保留可读状态。"""
    monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())
    loop_calls = []

    async def _fake_loop():
        """记录主循环被拉起。"""
        loop_calls.append(1)

    monkeypatch.setattr(monitor, "_monitor_loop", _fake_loop)

    async def _scenario():
        """顺序执行启用/暂停/停止。"""
        enabled = await monitor.enable(bvids=[" BV1 ", "", "BV2"])
        if monitor.monitor_task is not None:
            await monitor.monitor_task
        paused = await monitor.pause()
        stopped = await monitor.stop()
        return enabled, paused, stopped

    enabled, paused, stopped = asyncio.run(_scenario())
    assert enabled["enabled"] is True
    assert enabled["target_bvids"] == ["BV1", "BV2"]  # 去空白、过滤空串
    assert enabled["status"] == "running"
    assert loop_calls == [1]
    assert paused["paused"] is True
    assert paused["enabled"] is True  # 暂停仍保留 enabled
    assert paused["status"] == "paused"
    assert stopped["enabled"] is False
    assert stopped["status"] == "stopped"


def test_enable_reuses_alive_task(db, monkeypatch):
    """已有存活任务时 enable 不重复创建主循环任务。"""

    async def _scenario():
        """构造阻塞主循环并二次 enable。"""
        monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())
        started = asyncio.Event()

        async def _blocking_loop():
            """阻塞等待取消，模拟存活中的长任务。"""
            started.set()
            await asyncio.sleep(3600)

        monkeypatch.setattr(monitor, "_monitor_loop", _blocking_loop)
        await monitor.enable()
        first = monitor.monitor_task
        await started.wait()
        await monitor.enable()  # 任务存活 → 应复用
        second = monitor.monitor_task
        second.cancel()
        try:
            await second
        except asyncio.CancelledError:
            pass
        return first is second

    assert asyncio.run(_scenario()) is True


def test_start_follows_enabled_config(db, monkeypatch):
    """配置开启时 start 同时拉起 Cookie 巡检与评论采集。"""

    async def _scenario():
        """执行 start 并等待子任务。"""
        monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig({"monitor.enable": True}))

        async def _noop():
            """立即返回的占位协程。"""
            return None

        monkeypatch.setattr(monitor, "_cookie_loop", _noop)
        monkeypatch.setattr(monitor, "_monitor_loop", _noop)
        await monitor.start()
        if monitor.monitor_task:
            await monitor.monitor_task
        if monitor.cookie_task:
            await monitor.cookie_task
        return monitor.snapshot(), monitor

    snap, monitor = asyncio.run(_scenario())
    assert snap["enabled"] is True
    assert snap["status"] == "running"
    assert monitor.monitor_task is not None
    assert monitor.cookie_task is not None


def test_start_writes_stopped_when_config_disabled(db, monkeypatch):
    """配置关闭时 start 只拉 Cookie 巡检并写回停止态。"""

    async def _scenario():
        """执行 start 并等待子任务。"""
        monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig({"monitor.enable": False}))

        async def _noop():
            """立即返回的占位协程。"""
            return None

        monkeypatch.setattr(monitor, "_cookie_loop", _noop)
        monkeypatch.setattr(monitor, "_monitor_loop", _noop)
        await monitor.start()
        if monitor.cookie_task:
            await monitor.cookie_task
        return monitor.snapshot(), monitor

    snap, monitor = asyncio.run(_scenario())
    assert snap["enabled"] is False
    assert snap["status"] == "stopped"
    assert monitor.monitor_task is None
    assert monitor.cookie_task is not None  # Cookie 巡检始终拉起


def test_shutdown_cancels_and_marks_stopped(db):
    """shutdown 置位停止事件、取消两个后台任务并写停止态。"""

    async def _scenario():
        """构造两个阻塞任务并关闭。"""
        monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())

        async def _blocking():
            """阻塞等待取消。"""
            await asyncio.sleep(3600)

        monitor.monitor_task = asyncio.create_task(_blocking())
        monitor.cookie_task = asyncio.create_task(_blocking())
        await asyncio.sleep(0)  # 让两个任务真正启动
        await monitor.shutdown()
        return (
            monitor.stop_event.is_set(),
            monitor.monitor_task.cancelled(),
            monitor.cookie_task.cancelled(),
            monitor.snapshot()["status"],
        )

    is_set, monitor_cancelled, cookie_cancelled, status = asyncio.run(_scenario())
    assert is_set is True
    assert monitor_cancelled is True
    assert cookie_cancelled is True
    assert status == "stopped"


def test_shutdown_without_tasks_is_safe(db):
    """无任务时 shutdown 仍能安全写停止态。"""

    async def _scenario():
        """直接关闭空监控器。"""
        monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())
        await monitor.shutdown()
        return monitor.snapshot()["status"]

    assert asyncio.run(_scenario()) == "stopped"


# ---------------------------------------------------------------------------
# 增量采集流水线
# ---------------------------------------------------------------------------


def test_collect_targets_empty_returns_zero():
    """空目标列表直接返回 0，不访问采集器。"""
    monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())
    assert asyncio.run(monitor._collect_targets([])) == 0


class _Collector:
    """记录 bvid 并返回预置评论的采集器替身。"""

    def __init__(self, comments):
        """保存预置评论与调用记录。"""
        self.comments = comments
        self.calls = []

    async def collect_incremental_comments(self, bvid):
        """记录目标并返回增量评论。"""
        self.calls.append(bvid)
        return self.comments


class _Analyzer:
    """记录批次的舆情分析替身。"""

    def __init__(self):
        """初始化批次记录。"""
        self.batches = []

    def analyze_batch(self, comments):
        """记录输入并返回固定结果。"""
        self.batches.append(comments)
        return {"positive": 1}


class _Deduplicator:
    """记录输入的去重器替身。"""

    def __init__(self):
        """初始化调用记录。"""
        self.calls = []

    def deduplicate(self, comments):
        """返回去重结果（保留全部条目）。"""
        self.calls.append(comments)
        return {"deduplicated_comments": list(comments)}


class _FakeMonitor:
    """承载采集/分析/去重/预警/落库全链路的监控器替身。"""

    def __init__(self, comments):
        """初始化各子替身与调用记录。"""
        self.noise_rules = []
        self.COMMENT_SURGE_THRESHOLD = 2.0
        self.collector = _Collector(comments)
        self.analyzer = _Analyzer()
        self.deduplicator = _Deduplicator()
        self.sentiment_applied = []
        self.refine_calls = []
        self.alert_calls = []
        self.saved_records = []

    def _video_title(self, bvid):
        """返回固定的视频标题。"""
        return "标题-" + bvid

    def _analyze_with_title(self, comments, video_title):
        """忽略标题，转交舆情分析替身。"""
        return self.analyzer.analyze_batch(comments)

    async def _refine_sentiment_with_llm(self, bvid, comments, sentiment, *, video_title, llm_refine_enabled):
        """记录复核入参，返回带复核统计的新结果，验证下游使用的是复核后的结果。"""
        self.refine_calls.append((bvid, comments, sentiment, video_title, llm_refine_enabled))
        return {**sentiment, "llm_refined_count": 1}

    def _apply_sentiment_results(self, comments, result):
        """记录舆情结果回写。"""
        self.sentiment_applied.append((comments, result))

    async def _detect_alerts(self, bvid, comments, processed, sentiment, *, check_memory_surge):
        """记录预警检测入参并返回告警。"""
        assert not check_memory_surge
        self.alert_calls.append((bvid, processed, sentiment))
        return ["alert-1"]

    async def _save_monitoring_record(self, bvid, comments, alerts):
        """记录落库调用。"""
        self.saved_records.append((bvid, len(comments), alerts))


def test_collect_targets_runs_full_pipeline(db):
    """单个目标走完采集→分析→AI 复核→去重→预警→落库全链路，复核开关取自常驻配置。"""
    comments = [{"rpid": 1}, {"rpid": 2}]
    fake = _FakeMonitor(comments)
    monitor = ResidentCommentMonitor(lambda: fake, config=_FakeConfig({"monitor.llm_refine_enabled": True}))

    total = asyncio.run(monitor._collect_targets(["BV1"]))
    refined = {"positive": 1, "llm_refined_count": 1}
    assert total == 2
    assert fake.collector.calls == ["BV1"]
    assert fake.analyzer.batches == [comments]
    assert fake.refine_calls == [("BV1", comments, {"positive": 1}, "标题-BV1", True)]
    assert fake.sentiment_applied == [(comments, refined)]
    assert fake.deduplicator.calls == [comments]
    assert fake.alert_calls == [("BV1", comments, refined)]
    assert fake.saved_records == [("BV1", 2, ["alert-1"])]


class _PerTargetCollector:
    """按 bvid 返回预置结果的采集器替身；值为异常实例时抛出。"""

    def __init__(self, results):
        """保存 bvid -> 评论列表 / 异常 的映射与调用记录。"""
        self.results = results
        self.calls = []

    async def collect_incremental_comments(self, bvid):
        """记录目标并返回或抛出预置结果。"""
        self.calls.append(bvid)
        result = self.results[bvid]
        if isinstance(result, Exception):
            raise result
        return result


def test_collect_targets_processes_all_targets(db):
    """多个目标必须全部采集并累加入库数（#5-5：原 return 在循环内只处理第一个）。"""
    fake = _FakeMonitor([])
    fake.collector = _PerTargetCollector({"BV1": [], "BV2": [{"rpid": 1}, {"rpid": 2}], "BV3": [{"rpid": 3}]})
    monitor = ResidentCommentMonitor(lambda: fake, config=_FakeConfig())

    total = asyncio.run(monitor._collect_targets(["BV1", "BV2", "BV3"]))
    assert total == 3
    assert fake.collector.calls == ["BV1", "BV2", "BV3"]
    assert [record[0] for record in fake.saved_records] == ["BV2", "BV3"]
    assert monitor._last_collect_failures == []


def test_collect_targets_continues_after_single_failure(db):
    """单个目标失败不阻断其余目标，失败目标被记录。"""
    fake = _FakeMonitor([])
    fake.collector = _PerTargetCollector({"BV1": RuntimeError("-412"), "BV2": [{"rpid": 1}]})
    monitor = ResidentCommentMonitor(lambda: fake, config=_FakeConfig())

    total = asyncio.run(monitor._collect_targets(["BV1", "BV2"]))
    assert total == 1
    assert fake.collector.calls == ["BV1", "BV2"]
    assert monitor._last_collect_failures == [("BV1", "-412")]
    assert monitor._collect_failure_summary() == "BV1: -412"


def test_collect_targets_all_fail_raises():
    """全部目标失败时上抛，交给主循环走指数退避。"""
    fake = _FakeMonitor([])
    fake.collector = _PerTargetCollector({"BV1": RuntimeError("a"), "BV2": RuntimeError("b")})
    monitor = ResidentCommentMonitor(lambda: fake, config=_FakeConfig())

    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(monitor._collect_targets(["BV1", "BV2"]))
    assert "BV1: a" in str(excinfo.value)
    assert "BV2: b" in str(excinfo.value)


# ---------------------------------------------------------------------------
# 长循环（必须先解除"不退出"风险）
# ---------------------------------------------------------------------------


def test_monitor_loop_breaks_when_disabled(monkeypatch):
    """enabled=False 时主循环立即退出。"""
    monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())
    monkeypatch.setattr(monitor, "snapshot", lambda: {"enabled": False})
    asyncio.run(asyncio.wait_for(monitor._monitor_loop(), timeout=2))


def test_monitor_loop_paused_sleeps_interval_then_exits(db, monkeypatch):
    """暂停态跳过采集，按配置间隔睡眠；拦截 _sleep_or_stop 记录延迟并置位 stop_event 退出。"""
    monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig({"monitor.check_interval": 300}))
    sleeps = []

    async def _fake_sleep_or_stop(delay):
        """记录延迟并置位停止事件，避免死循环。"""
        sleeps.append(delay)
        monitor.stop_event.set()
        return True

    monkeypatch.setattr(monitor, "_sleep_or_stop", _fake_sleep_or_stop)
    monkeypatch.setattr(monitor_module.random, "uniform", lambda low, high: 0.0)
    monkeypatch.setattr(
        monitor,
        "snapshot",
        lambda: {"enabled": True, "paused": True, "target_bvids": [], "total_collected": 0},
    )

    asyncio.run(asyncio.wait_for(monitor._monitor_loop(), timeout=2))
    assert sleeps == [300]


def test_monitor_loop_backoff_on_collect_failure(db, monkeypatch):
    """采集失败时按指数退避睡眠，并持久化失败次数与错误。"""
    monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig({"monitor.check_interval": 300}))

    async def _boom(bvids):
        """模拟采集失败。"""
        raise RuntimeError("collect boom")

    monkeypatch.setattr(monitor, "_collect_targets", _boom)

    sleeps = []

    async def _fake_sleep_or_stop(delay):
        """记录退避延迟并置位停止事件。"""
        sleeps.append(delay)
        monitor.stop_event.set()
        return True

    monkeypatch.setattr(monitor, "_sleep_or_stop", _fake_sleep_or_stop)
    monkeypatch.setattr(monitor_module.random, "uniform", lambda low, high: 0.0)
    monkeypatch.setattr(
        monitor,
        "snapshot",
        lambda: {"enabled": True, "paused": False, "target_bvids": ["BV1"], "total_collected": 0},
    )

    asyncio.run(asyncio.wait_for(monitor._monitor_loop(), timeout=2))
    assert sleeps == [600]  # min(1800, 300 * 2**1)
    row = _read_state(db)
    assert row.consecutive_failures == 1
    assert row.last_error == "collect boom"
    assert row.status == "running"


def test_monitor_loop_partial_failure_records_last_error(db, monkeypatch):
    """部分目标失败：不退避、失败计数归零，但 last_error 记录失败目标。"""
    fake = _FakeMonitor([])
    fake.collector = _PerTargetCollector({"BV1": RuntimeError("-412"), "BV2": [{"rpid": 1}]})
    monitor = ResidentCommentMonitor(lambda: fake, config=_FakeConfig({"monitor.check_interval": 300}))
    updates = []
    sleeps = []

    async def _fake_sleep_or_stop(delay):
        """记录延迟并置位停止事件。"""
        sleeps.append(delay)
        monitor.stop_event.set()
        return True

    monkeypatch.setattr(monitor, "_sleep_or_stop", _fake_sleep_or_stop)
    monkeypatch.setattr(monitor_module.random, "uniform", lambda low, high: 0.0)
    monkeypatch.setattr(monitor, "_update", lambda **fields: updates.append(fields))
    monkeypatch.setattr(
        monitor,
        "snapshot",
        lambda: {"enabled": True, "paused": False, "target_bvids": ["BV1", "BV2"], "total_collected": 0},
    )

    asyncio.run(asyncio.wait_for(monitor._monitor_loop(), timeout=2))
    assert sleeps == [300]  # 正常轮询间隔，而非退避
    assert updates[-1]["consecutive_failures"] == 0
    assert updates[-1]["total_collected"] == 1
    assert updates[-1]["last_error"] == "BV1: -412"


def test_stop_interrupts_sleeping_monitor_and_allows_immediate_restart(db, monkeypatch):
    """stop() 立即打断 300s 睡眠退出旧任务，再 enable() 立即创建新任务按新目标采集，且不误伤全局 stop_event。"""

    async def _scenario():
        config = _FakeConfig({"monitor.check_interval": 300})
        monitor = ResidentCommentMonitor(lambda: None, config=config)
        batches = []
        entered_round = asyncio.Event()

        async def _fake_collect(bvids):
            batches.append(list(bvids))
            entered_round.set()
            return 0

        monkeypatch.setattr(monitor, "_collect_targets", _fake_collect)

        # 模拟一个仍在存活的全局任务，确保 stop() 不会误置全局 stop_event。
        cookie_cancelled = False

        async def _alive_cookie():
            nonlocal cookie_cancelled
            try:
                await monitor.stop_event.wait()
            except asyncio.CancelledError:
                cookie_cancelled = True
                raise

        monitor.cookie_task = asyncio.create_task(_alive_cookie())

        await monitor.enable(bvids=["BV1"])
        first_task = monitor.monitor_task
        await asyncio.wait_for(entered_round.wait(), timeout=2)
        # 让 _monitor_loop 进入 300s 的 _sleep_or_stop。
        await asyncio.sleep(0.02)

        # stop() 应在毫秒级回收旧 task，不能等 300s，且不得触碰全局 stop_event。
        stopped = await asyncio.wait_for(monitor.stop(), timeout=1)
        assert stopped["status"] == "stopped"
        assert stopped["enabled"] is False
        assert first_task.done() is True
        assert monitor.stop_event.is_set() is False
        assert monitor.cookie_task.done() is False and cookie_cancelled is False

        # 立刻以新 BV 列表重新 enable()，必须创建新 task 并马上按新目标开跑。
        entered_round.clear()
        restarted = await monitor.enable(bvids=["BV2"])
        second_task = monitor.monitor_task
        await asyncio.wait_for(entered_round.wait(), timeout=1)
        assert second_task is not first_task
        assert restarted["status"] == "running"
        assert restarted["target_bvids"] == ["BV2"]
        assert batches == [["BV1"], ["BV2"]]

        await monitor.shutdown()
        assert monitor.stop_event.is_set() is True

    asyncio.run(_scenario())


def test_cookie_loop_breaks_on_stop_event(db, monkeypatch):
    """Cookie 巡检：替身校验后置位 stop_event，循环单轮退出（不挂死）。"""
    monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())

    class _Pool:
        """记录巡检次数并在首轮置位停止事件的 Cookie 池替身。"""

        def __init__(self) -> None:
            """初始化间隔与计数。"""
            self.check_interval = 30
            self.checks = 0

        async def check_all_cookies(self, session):
            """记录一次巡检并置位停止事件。"""
            self.checks += 1
            monitor.stop_event.set()

    pool = _Pool()
    monkeypatch.setattr(monitor_module, "get_cookie_pool", lambda: pool)

    asyncio.run(asyncio.wait_for(monitor._cookie_loop(), timeout=2))
    assert pool.checks == 1
    assert monitor.stop_event.is_set()


# ---------------------------------------------------------------------------
# watch 常驻 task（第 6 批收尾）：默认关闭 / 单实例守卫 / shutdown 真停 / 惰性装配
# ---------------------------------------------------------------------------
# 约定：用阻塞式协程替身模拟"存活中的 watch 循环"（立即返回的替身会真的结束，
# 无法观察到 task_running=True 与单实例守卫）；全程不触网、不烧配额。


def test_start_does_not_create_watch_task_by_default(db, monkeypatch):
    """默认配置（未配 monitor.watch_enable）时 start 不拉起 watch 常驻循环。"""

    async def _scenario():
        """执行 start 并等待 Cookie 替身。"""
        monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())

        async def _noop():
            """立即返回的占位协程。"""
            return None

        monkeypatch.setattr(monitor, "_cookie_loop", _noop)
        await monitor.start()
        if monitor.cookie_task:
            await monitor.cookie_task
        return monitor

    monitor = asyncio.run(_scenario())
    assert monitor.watch_task is None
    assert monitor.snapshot()["watch_task_running"] is False


def test_start_creates_watch_task_when_enabled(db, monkeypatch):
    """monitor.watch_enable=True 时 start 拉起 watch task，且 snapshot 报 watch_task_running=True。"""

    async def _scenario():
        """执行 start，观测 watch task 存活后再关闭。"""
        monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig({"monitor.watch_enable": True}))
        entered = asyncio.Event()

        async def _blocking_watch():
            """阻塞等待取消，模拟存活中的 watch 常驻循环。"""
            entered.set()
            await asyncio.sleep(3600)

        async def _noop():
            """立即返回的占位协程。"""
            return None

        monkeypatch.setattr(monitor, "_watch_loop", _blocking_watch)
        monkeypatch.setattr(monitor, "_cookie_loop", _noop)
        await monitor.start()
        await entered.wait()
        running = monitor.snapshot()["watch_task_running"]
        task = monitor.watch_task
        await monitor.shutdown()
        return running, task

    running, task = asyncio.run(_scenario())
    assert running is True
    assert task is not None
    assert task.get_name() == "bili-watch"
    assert task.done() is True


def test_start_reuses_alive_watch_task(db, monkeypatch):
    """重复 start 两次只保留一条 watch task（单实例守卫）。"""

    async def _scenario():
        """连续两次 start，比较 watch task 是否同一对象。"""
        monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig({"monitor.watch_enable": True}))
        entered = asyncio.Event()

        async def _blocking_watch():
            """阻塞等待取消。"""
            entered.set()
            await asyncio.sleep(3600)

        async def _noop():
            """立即返回的占位协程。"""
            return None

        monkeypatch.setattr(monitor, "_watch_loop", _blocking_watch)
        monkeypatch.setattr(monitor, "_cookie_loop", _noop)
        await monitor.start()
        await entered.wait()
        first = monitor.watch_task
        await monitor.start()  # 已有存活 watch task → 应复用
        second = monitor.watch_task
        await monitor.shutdown()
        return first is second

    assert asyncio.run(_scenario()) is True


def test_shutdown_cancels_watch_task(db, monkeypatch):
    """shutdown 将 watch task 纳入统一 cancel + await：置 stop_event 且任务真结束。"""

    async def _scenario():
        """拉起阻塞 watch task 后 shutdown。"""
        monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig({"monitor.watch_enable": True}))
        entered = asyncio.Event()

        async def _blocking_watch():
            """阻塞等待取消。"""
            entered.set()
            await asyncio.sleep(3600)

        monkeypatch.setattr(monitor, "_watch_loop", _blocking_watch)
        monitor._ensure_watch_task()  # 不经 start，隔离 watch 启停本身
        await entered.wait()
        await monitor.shutdown()
        return monitor.stop_event.is_set(), monitor.watch_task

    is_set, task = asyncio.run(_scenario())
    assert is_set is True
    assert task.done() is True
    assert task.cancelled() is True  # 以取消收尾：CancelledError 未被吞


def test_shutdown_leaves_no_dangling_watch_task(db, monkeypatch):
    """shutdown 后不留悬挂协程（无 pending task）。"""

    async def _scenario():
        """shutdown 后统计除当前协程外仍存活的 task。"""
        monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig({"monitor.watch_enable": True}))
        entered = asyncio.Event()

        async def _blocking_watch():
            """阻塞等待取消。"""
            entered.set()
            await asyncio.sleep(3600)

        monkeypatch.setattr(monitor, "_watch_loop", _blocking_watch)
        monitor._ensure_watch_task()
        await entered.wait()
        await monitor.shutdown()
        current = asyncio.current_task()
        return [t for t in asyncio.all_tasks() if t is not current and not t.done()]

    assert asyncio.run(_scenario()) == []


def test_default_config_never_builds_watch_service(db, monkeypatch):
    """默认配置下 start()/shutdown() 都不装配 watch 服务：无任何路径拉起 watch 循环。"""
    calls = []

    def _factory():
        """若被调用即记录并失败（惰性装配的反向断言）。"""
        calls.append(1)
        raise AssertionError("默认配置下不应构造 watch 服务")

    async def _scenario():
        """走完 start + shutdown 全流程。"""
        monitor = ResidentCommentMonitor(
            lambda: None, config=_FakeConfig(), watch_service_factory=_factory
        )

        async def _noop():
            """立即返回的占位协程。"""
            return None

        monkeypatch.setattr(monitor, "_cookie_loop", _noop)
        monkeypatch.setattr(monitor, "_monitor_loop", _noop)
        await monitor.start()
        if monitor.cookie_task:
            await monitor.cookie_task
        await monitor.shutdown()
        return monitor

    monitor = asyncio.run(_scenario())
    assert calls == []  # 工厂从未被调用 → 未构造 watch 服务
    assert monitor.watch_task is None
    assert monitor.snapshot()["watch_task_running"] is False


def test_watch_runtime_control_serializes_toggle_and_guards_startup(db):
    """运行时启停串行且不误伤全局停止信号；装配失败不落盘、不留假运行任务。"""
    bad_cfg = _FakeConfig()
    bad_monitor = ResidentCommentMonitor(
        lambda: None,
        config=bad_cfg,
        watch_service_factory=lambda: (_ for _ in ()).throw(RuntimeError("invalid watch config")),
    )
    with pytest.raises(RuntimeError, match="invalid watch config"):
        asyncio.run(bad_monitor.enable_watch())
    assert bad_cfg.saved == [] and bad_monitor.watch_task is None

    async def _scenario():
        config = _FakeConfig()
        calls, first_cancelled, release_first = [], asyncio.Event(), asyncio.Event()

        async def _loop(*, interval_s, stop_event):
            calls.append((interval_s, stop_event))
            if len(calls) == 1:
                try:
                    await asyncio.Event().wait()
                finally:
                    first_cancelled.set()
                    await release_first.wait()
            else:
                await asyncio.Event().wait()

        service = type("WatchService", (), {"_loop": staticmethod(_loop)})()
        monitor = ResidentCommentMonitor(lambda: None, config=config, watch_service_factory=lambda: service)
        await monitor.enable_watch()
        first_task = monitor.watch_task

        disabling = asyncio.create_task(monitor.disable_watch())
        await first_cancelled.wait()
        enabling = asyncio.create_task(monitor.enable_watch())
        await asyncio.sleep(0)
        assert not enabling.done()
        release_first.set()
        await asyncio.wait_for(asyncio.gather(disabling, enabling), timeout=1)

        assert monitor.watch_task is not first_task and monitor.snapshot()["watch_task_running"] is True
        assert len(calls) == 2 and all(ev is monitor._watch_stop_event for _, ev in calls)
        assert not monitor.stop_event.is_set()

        await monitor.disable_watch()
        assert monitor.snapshot()["watch_task_running"] is False and not monitor.stop_event.is_set()
        return config.saved

    saved = asyncio.run(_scenario())
    assert saved[0] == ("monitor.watch_enable", True) and saved[-1] == ("monitor.watch_enable", False)


# ---------------------------------------------------------------------------
# E49 启动整编接线（第1批）：build_watch_service 构造即跑一次 startup_reconcile
# ---------------------------------------------------------------------------


def _patch_reconciler_startup(monkeypatch, impl):
    """把 04 对账器 ``EventWatchDemandReconciler.startup_reconcile`` 换成替身。

    Args:
        monkeypatch: pytest 临时替换工具。
        impl: 替换实现的函数（签名 ``(self, session, *, now_s=None)``）。

    Returns:
        type: ``EventWatchDemandReconciler`` 类对象（便于按需进一步断言）。
    """
    from modules.hotspot.event_watch_demands import EventWatchDemandReconciler

    monkeypatch.setattr(EventWatchDemandReconciler, "startup_reconcile", impl)
    return EventWatchDemandReconciler


class _MinimalSession:
    """启动整编用的最小会话替身：只记录 commit / rollback / close。"""

    def __init__(self) -> None:
        """初始化三类调用计数。"""
        self.committed = 0
        self.rolled_back = 0
        self.closed = 0

    def commit(self) -> None:
        """累加提交次数。"""
        self.committed += 1

    def rollback(self) -> None:
        """累加回滚次数。"""
        self.rolled_back += 1

    def close(self) -> None:
        """累加关闭次数。"""
        self.closed += 1


def test_build_watch_service_triggers_startup_reconcile_once(monkeypatch):
    """装配层构造 watch 服务即触发一次 startup_reconcile：默认开、只跑一次、单事务提交。"""
    calls = []

    def _spy(self, session, *, now_s=None):
        """记录被调用并返回空快照。"""
        calls.append(now_s)
        return {}

    _patch_reconciler_startup(monkeypatch, _spy)

    session = _MinimalSession()
    monkeypatch.setattr(monitor_module, "get_session", lambda: session)

    service = monitor_module.build_watch_service()

    assert service is not None
    assert len(calls) == 1  # 构造即被调一次（默认开关为 True）
    assert session.committed == 1  # recover + reconcile 同事务，末尾一次提交
    assert session.closed == 1  # 会话被关闭，无泄漏


def test_build_watch_service_startup_reconcile_failure_does_not_block(monkeypatch):
    """startup_reconcile 抛异常时只回滚 + 记日志，构造照常返回服务（绝不阻塞启动）。"""

    def _boom(self, session, *, now_s=None):
        """模拟启动整编失败。"""
        raise RuntimeError("startup reconcile boom")

    _patch_reconciler_startup(monkeypatch, _boom)

    session = _MinimalSession()
    monkeypatch.setattr(monitor_module, "get_session", lambda: session)

    service = monitor_module.build_watch_service()  # 不应抛出

    assert service is not None
    assert session.committed == 0
    assert session.rolled_back == 1
    assert session.closed == 1


def test_build_watch_service_startup_reconcile_can_be_disabled(monkeypatch):
    """显式传 startup_reconcile=False 时不跑启动整编（开关可关，供测试 / 运维）。"""
    calls = []

    def _spy(self, session, *, now_s=None):
        """记录被调用。"""
        calls.append(now_s)
        return {}

    _patch_reconciler_startup(monkeypatch, _spy)

    session = _MinimalSession()
    monkeypatch.setattr(monitor_module, "get_session", lambda: session)

    service = monitor_module.build_watch_service(startup_reconcile=False)

    assert service is not None
    assert calls == []  # 开关关闭 → 不跑
    assert session.committed == 0
    assert session.closed == 0


# ---------------------------------------------------------------------------
# W3（07 执行案 §10.2）：默认工厂真实加载 watch_scheduler 策略；kwargs 优先
# ---------------------------------------------------------------------------


def test_build_watch_service_default_wires_policy_budget():
    """§10.2：未注入 budget 时按 watch_scheduler 策略造唯一真预算（partitioned）。"""
    from modules.hotspot.risk_control import RequestBudget

    service = monitor_module.build_watch_service(startup_reconcile=False)

    assert isinstance(service.budget, RequestBudget)
    # config/budget.yaml 的 watch_scheduler 段为 partitioned -> 类别窗真启用。
    assert service.budget.category_limits is not None


def test_build_watch_service_explicit_budget_skips_policy(monkeypatch):
    """§10.2：显式注入 budget 时 kwargs 优先，绝不读真实配置，也不再造第二个预算。"""
    from modules.hotspot import risk_control
    from modules.hotspot.risk_control import RequestBudget

    def _boom(*_a, **_k):
        raise AssertionError("显式注入 budget 时不应读真实配置")

    monkeypatch.setattr(risk_control, "load_watch_scheduler_policy", _boom)
    injected = RequestBudget(per_minute=3, per_hour=30, per_day=300)

    service = monitor_module.build_watch_service(budget=injected, startup_reconcile=False)

    assert service.budget is injected


def test_cookie_loop_exits_cleanly_without_reraising(db, monkeypatch, quiet_logger):
    """正常退出（stop_event 置位）不得 reraise RuntimeError，也不得记成异常日志（#100）。"""
    monitor = ResidentCommentMonitor(lambda: None, config=_FakeConfig())

    class _Pool:
        """首轮巡检后置位停止事件的 Cookie 池替身。"""

        def __init__(self) -> None:
            """初始化间隔与巡检计数。"""
            self.check_interval = 30
            self.checks = 0

        async def check_all_cookies(self, session):
            """记录一次巡检并请求停止。"""
            self.checks += 1
            monitor.stop_event.set()

    pool = _Pool()
    monkeypatch.setattr(monitor_module, "get_cookie_pool", lambda: pool)

    # 修复前此处会因裸 raise 落入 except 分支，记一条 "Cookie常驻任务退出" 异常日志；
    # 正常退出必须走清理分支，只留一条 info，且不得是异常级。
    asyncio.run(asyncio.wait_for(monitor._cookie_loop(), timeout=2))

    assert pool.checks == 1
    messages = [str(call[1][0]) if call[1] else "" for call in quiet_logger.calls]
    assert any("已停止" in message for message in messages)
    assert [call for call in quiet_logger.calls if call[0] in ("error", "exception")] == []
