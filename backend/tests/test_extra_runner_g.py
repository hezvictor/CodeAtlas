"""app.api_runner 启动器的补充测试。

启动器会构造 uvicorn.Server 并交给 asyncio.Runner；这里全部替换成记录型替身，
只验证参数解析、工厂选择与调用顺序，绝不真正监听端口。
"""

import asyncio
import runpy
import sys
import warnings
from types import SimpleNamespace

import pytest

from app import api_runner


class FakeConfig:
    """记录 uvicorn.Config 的入参。"""

    instances = []

    def __init__(self, app, **options):
        self.app = app
        self.options = options
        FakeConfig.instances.append(self)


class FakeServer:
    """记录被挂载的配置，并把 serve() 实现成不挂起的协程。"""

    instances = []

    def __init__(self, config):
        self.config = config
        self.started = False
        FakeServer.instances.append(self)

    async def serve(self):
        self.started = True
        return "fake-serve"


class FakeRunner:
    """记录 loop_factory；run() 直接驱动协程而不启动事件循环。"""

    instances = []

    def __init__(self, *, loop_factory=None):
        self.loop_factory = loop_factory
        self.entered = False
        self.exited = False
        self.coroutine_name = None
        self.result = None
        FakeRunner.instances.append(self)

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.exited = True
        return False

    def run(self, coro):
        self.coroutine_name = type(coro).__name__
        try:
            coro.send(None)
        except StopIteration as stop:
            self.result = stop.value
        else:  # pragma: no cover - 替身 serve() 不含 await，不会挂起
            raise AssertionError("serve() 意外挂起，替身应保持同步完成")
        return self.result


def _reset():
    FakeConfig.instances.clear()
    FakeServer.instances.clear()
    FakeRunner.instances.clear()


async def test_main_builds_server_with_defaults_and_win32_factory(monkeypatch):
    """Windows 上选择 SelectorEventLoop，保证 psycopg 异步 checkpoint 可用。"""
    _reset()
    win32_factory = object()
    monkeypatch.setattr(sys, "argv", ["api_runner"])
    monkeypatch.setattr(
        api_runner, "uvicorn", SimpleNamespace(Config=FakeConfig, Server=FakeServer)
    )
    monkeypatch.setattr(
        api_runner,
        "asyncio",
        SimpleNamespace(
            Runner=FakeRunner,
            SelectorEventLoop=win32_factory,
            new_event_loop=object(),
        ),
    )
    monkeypatch.setattr(api_runner, "sys", SimpleNamespace(platform="win32"))

    api_runner.main()

    config = FakeConfig.instances[0]
    assert config.app == "app.main:app"
    assert config.options == {"host": "127.0.0.1", "port": 8000}
    server = FakeServer.instances[0]
    assert server.config is config
    assert server.started is True
    runner = FakeRunner.instances[0]
    assert runner.loop_factory is win32_factory
    assert runner.coroutine_name == "coroutine"
    assert runner.result == "fake-serve"
    assert (runner.entered, runner.exited) == (True, True)


async def test_main_parses_custom_host_and_port_and_uses_new_event_loop(monkeypatch):
    """非 Windows 上使用 asyncio.new_event_loop，并透传命令行 host/port。"""
    _reset()
    posix_factory = object()
    monkeypatch.setattr(sys, "argv", ["api_runner", "--host", "0.0.0.0", "--port", "9000"])
    monkeypatch.setattr(
        api_runner, "uvicorn", SimpleNamespace(Config=FakeConfig, Server=FakeServer)
    )
    monkeypatch.setattr(
        api_runner,
        "asyncio",
        SimpleNamespace(
            Runner=FakeRunner,
            SelectorEventLoop=object(),
            new_event_loop=posix_factory,
        ),
    )
    monkeypatch.setattr(api_runner, "sys", SimpleNamespace(platform="linux"))

    api_runner.main()

    assert FakeConfig.instances[0].options == {"host": "0.0.0.0", "port": 9000}
    assert FakeRunner.instances[0].loop_factory is posix_factory
    assert FakeServer.instances[0].started is True


async def test_main_rejects_non_integer_port_before_creating_server(monkeypatch):
    """argparse 的 type=int 在构造 uvicorn 之前就拒绝非法端口。"""
    _reset()
    monkeypatch.setattr(sys, "argv", ["api_runner", "--port", "not-a-port"])

    with pytest.raises(SystemExit) as exc_info:
        api_runner.main()

    assert exc_info.value.code == 2
    assert FakeConfig.instances == []
    assert FakeServer.instances == []
    assert FakeRunner.instances == []


async def test_module_entrypoint_invokes_main_under_dunder_main(monkeypatch):
    """以 __main__ 运行时（python -m app.api_runner）确实进入 main()。"""
    _reset()
    monkeypatch.setattr(sys, "argv", ["api_runner", "--port", "8123"])
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("uvicorn.Config", FakeConfig)
    monkeypatch.setattr("uvicorn.Server", FakeServer)
    monkeypatch.setattr(asyncio, "Runner", FakeRunner)
    monkeypatch.setattr(asyncio, "SelectorEventLoop", object())

    with warnings.catch_warnings():
        # 直接调用用例已导入过该模块，runpy 重复执行时会给出提示，属预期噪声。
        warnings.simplefilter("ignore", RuntimeWarning)
        runpy.run_module("app.api_runner", run_name="__main__")

    assert FakeConfig.instances[0].app == "app.main:app"
    assert FakeConfig.instances[0].options == {"host": "127.0.0.1", "port": 8123}
    assert FakeServer.instances[0].started is True
    runner = FakeRunner.instances[0]
    assert runner.result == "fake-serve"
    assert (runner.entered, runner.exited) == (True, True)
