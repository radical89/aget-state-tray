import os
import sys
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from aget_state_tray import unit_object_path


def test_unit_object_path_escapes_dash_and_dot():
    assert unit_object_path("llama-server.service") == (
        "/org/freedesktop/systemd1/unit/llama_2dserver_2eservice"
    )


from aget_state_tray import map_state, VisualState


@pytest.mark.parametrize("active,sub,expected", [
    ("active", "running", VisualState.RUNNING),
    ("inactive", "dead", VisualState.STOPPED),
    ("", "", VisualState.STOPPED),
    ("activating", "start", VisualState.TRANSITION),
    ("deactivating", "stop", VisualState.TRANSITION),
    ("reloading", "reload", VisualState.TRANSITION),
    ("failed", "failed", VisualState.FAILED),
    ("activating", "auto-restart", VisualState.FAILED),
])
def test_map_state(active, sub, expected):
    assert map_state(active, sub) == expected


from aget_state_tray import click_verb


@pytest.mark.parametrize("active,sub,expected", [
    ("active", "running", "stop"),
    ("inactive", "dead", "start"),
    ("activating", "start", None),         # transition: ignore clicks
    ("deactivating", "stop", None),
    ("activating", "auto-restart", "stop"),  # crash loop: kill it
    ("failed", "failed", "start"),           # clean failure: retry
])
def test_click_verb(active, sub, expected):
    assert click_verb(active, sub) == expected


from aget_state_tray import discover_models


def test_discover_models_finds_gguf_excludes_mmproj(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "model-q4.gguf").touch()
    (tmp_path / "a" / "mmproj-BF16.gguf").touch()
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "other.gguf").touch()
    (tmp_path / "notes.txt").touch()
    assert discover_models(tmp_path) == ["a/model-q4.gguf", "b/other.gguf"]


def test_discover_models_missing_dir_returns_empty(tmp_path):
    assert discover_models(tmp_path / "nope") == []


def test_discover_models_empty_dir_returns_empty(tmp_path):
    assert discover_models(tmp_path) == []


from aget_state_tray import load_config, compose_args, display_name, Config

SAMPLE_TOML = '''
models_dir = "~/models"

[defaults]
args = "--n-gpu-layers 99 --ctx-size 16384"

[models."qwen/q.gguf"]
args = "--spec-type draft-mtp"

[models."gem/g.gguf"]
args = "--mmproj /x/mmproj.gguf"
name = "Gemma (vision)"
'''


def test_load_config_parses_defaults_and_models(tmp_path):
    f = tmp_path / "models.toml"
    f.write_text(SAMPLE_TOML)
    cfg = load_config(f)
    assert cfg.models_dir == Path(os.path.expanduser("~/models"))
    assert cfg.default_args == "--n-gpu-layers 99 --ctx-size 16384"
    assert cfg.model_args["qwen/q.gguf"] == "--spec-type draft-mtp"
    assert cfg.model_names["gem/g.gguf"] == "Gemma (vision)"


def test_load_config_missing_file_returns_default(tmp_path):
    cfg = load_config(tmp_path / "absent.toml")
    assert isinstance(cfg, Config)
    assert cfg.default_args == ""


def test_load_config_malformed_returns_default(tmp_path):
    f = tmp_path / "bad.toml"
    f.write_text("this is = = not toml")
    cfg = load_config(f)
    assert cfg.default_args == ""


def test_load_config_wrong_types_return_default(tmp_path):
    # Valid TOML, wrong shapes: must fall back rather than crash on startup.
    f = tmp_path / "wrong.toml"
    f.write_text('models_dir = 42\ndefaults = "not a table"\n')
    cfg = load_config(f)
    assert cfg.models_dir == Path(os.path.expanduser("~/models"))
    assert cfg.default_args == ""


def test_compose_args_empty_defaults_and_extras_returns_empty(tmp_path):
    cfg = Config(models_dir=tmp_path)
    assert compose_args(cfg, "x.gguf") == ""


def test_compose_args_appends_per_model_to_defaults(tmp_path):
    f = tmp_path / "models.toml"
    f.write_text(SAMPLE_TOML)
    cfg = load_config(f)
    assert compose_args(cfg, "qwen/q.gguf") == (
        "--n-gpu-layers 99 --ctx-size 16384 --spec-type draft-mtp"
    )


def test_compose_args_unlisted_model_gets_defaults_only(tmp_path):
    f = tmp_path / "models.toml"
    f.write_text(SAMPLE_TOML)
    cfg = load_config(f)
    assert compose_args(cfg, "unknown/x.gguf") == "--n-gpu-layers 99 --ctx-size 16384"


def test_display_name_override_and_fallback(tmp_path):
    f = tmp_path / "models.toml"
    f.write_text(SAMPLE_TOML)
    cfg = load_config(f)
    assert display_name(cfg, "gem/g.gguf") == "Gemma (vision)"
    assert display_name(cfg, "qwen/q.gguf") == "q"


from aget_state_tray import render_env, parse_env, write_env, current_model


def test_env_round_trip():
    text = render_env("/m/model.gguf", "--ctx-size 16384 --port 8080")
    model, args = parse_env(text)
    assert model == "/m/model.gguf"
    assert args == "--ctx-size 16384 --port 8080"


def test_model_bin_override(tmp_path):
    f = tmp_path / "models.toml"
    f.write_text(SAMPLE_TOML + '\n[models."b/b.gguf"]\nbin = "~/fork/llama-server"\n')
    cfg = load_config(f)
    assert cfg.model_bins == {"b/b.gguf": os.path.expanduser("~/fork/llama-server")}
    assert "LLAMA_BIN=/f/ls\n" in render_env("/m/b.gguf", "", "/f/ls")
    assert "LLAMA_BIN" not in render_env("/m/q.gguf", "")


def test_parse_env_ignores_blank_and_unknown_lines():
    model, args = parse_env("# comment\nLLAMA_MODEL=/x.gguf\n\nFOO=bar\nLLAMA_ARGS=--a\n")
    assert model == "/x.gguf"
    assert args == "--a"


def test_write_env_creates_dir_and_file(tmp_path):
    target = tmp_path / "sub" / "current.env"
    write_env(target, "/m/x.gguf", "--port 8080")
    assert target.exists()
    assert current_model(target) == "/m/x.gguf"


def test_current_model_missing_file_returns_empty(tmp_path):
    assert current_model(tmp_path / "absent.env") == ""


from aget_state_tray import parse_vram, read_vram, read_vram_smi, Nvml, NVML


def test_parse_vram_valid():
    used, total = parse_vram("14634, 16303\n")
    assert used == pytest.approx(14634 / 1024, rel=1e-3)
    assert total == pytest.approx(16303 / 1024, rel=1e-3)


@pytest.mark.parametrize("text", ["", "[N/A], [N/A]\n", "not a number\n", "14634\n"])
def test_parse_vram_bad_returns_none(text):
    assert parse_vram(text) is None


def test_read_vram_smi_returns_tuple():
    mock = MagicMock()
    mock.stdout = "14634, 16303\n"
    with patch("aget_state_tray.subprocess.run", return_value=mock):
        assert read_vram_smi() is not None


def test_read_vram_smi_missing_returns_none():
    with patch("aget_state_tray.subprocess.run", side_effect=FileNotFoundError):
        assert read_vram_smi() is None


def test_read_vram_smi_timeout_returns_none():
    with patch("aget_state_tray.subprocess.run",
               side_effect=subprocess.TimeoutExpired("nvidia-smi", 2)):
        assert read_vram_smi() is None


def test_read_vram_falls_back_to_smi_without_nvml():
    """No NVML (no driver, or a non-NVIDIA box) must still yield whole-GPU numbers."""
    mock = MagicMock()
    mock.stdout = "14634, 16303\n"
    with patch.object(NVML, "memory", return_value=None), \
         patch("aget_state_tray.subprocess.run", return_value=mock) as run:
        assert read_vram(1234) == pytest.approx((14634 / 1024, 16303 / 1024))
    run.assert_called_once()


def test_read_vram_prefers_process_memory_over_device_total():
    """The whole-GPU figure includes games and the compositor; when NVML can
    attribute memory to llama-server's pid, that is what the icon must show."""
    with patch.object(NVML, "memory", return_value=(14.0, 15.9)), \
         patch.object(NVML, "process_memory", return_value=12.3) as pm:
        assert read_vram(4321) == (12.3, 15.9)
    pm.assert_called_once_with(4321)


def test_read_vram_uses_device_total_when_pid_has_no_allocation():
    """A model still loading holds no GPU allocation yet — fall back, do not
    report 0 GB."""
    with patch.object(NVML, "memory", return_value=(14.0, 15.9)), \
         patch.object(NVML, "process_memory", return_value=None):
        assert read_vram(4321) == (14.0, 15.9)


def test_read_vram_pid_zero_skips_process_lookup():
    with patch.object(NVML, "memory", return_value=(14.0, 15.9)), \
         patch.object(NVML, "process_memory") as pm:
        assert read_vram(0) == (14.0, 15.9)
    pm.assert_not_called()


def test_nvml_missing_v3_symbol_returns_none():
    """Older drivers expose _v2 with a different struct; absence of _v3 must
    degrade to the whole-device figure, not crash the 5 s poll."""
    n = Nvml()
    lib = MagicMock()
    lib.nvmlInit_v2.return_value = 0
    lib.nvmlDeviceGetHandleByIndex_v2.return_value = 0
    del lib.nvmlDeviceGetComputeRunningProcesses_v3
    with patch("aget_state_tray.ctypes.CDLL", return_value=lib):
        assert n.process_memory(123) is None


def test_nvml_unavailable_latches_and_returns_none():
    """A missing libnvidia-ml must be probed once, not on every 5 s poll."""
    n = Nvml()
    with patch("aget_state_tray.ctypes.CDLL", side_effect=OSError) as cdll:
        assert n.memory() is None
        assert n.process_memory(1) is None
        assert n.memory() is None
    cdll.assert_called_once()


from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication
from aget_state_tray import make_icon


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.mark.parametrize("state", list(VisualState))
def test_make_icon_each_state_non_null(qapp, state):
    icon = make_icon(state, "AI", "!")
    assert isinstance(icon, QIcon)
    assert not icon.isNull()


def test_make_icon_single_line(qapp):
    assert not make_icon(VisualState.STOPPED, "AI").isNull()


def test_make_icon_no_label(qapp):
    assert not make_icon(VisualState.RUNNING).isNull()


from aget_state_tray import get_unit_state, systemctl_run, Tray, CURRENT_ENV


def test_get_unit_state_reads_active_and_sub(qapp):
    from PyQt6.QtDBus import QDBusConnection, QDBusMessage

    def make_reply(value):
        r = MagicMock()
        r.type.return_value = QDBusMessage.MessageType.ReplyMessage
        r.arguments.return_value = [value]
        return r

    mock_iface = MagicMock()
    mock_iface.call.side_effect = [make_reply("active"), make_reply("running")]
    with patch("aget_state_tray.QDBusInterface", return_value=mock_iface):
        active, sub = get_unit_state(QDBusConnection.sessionBus())
    assert (active, sub) == ("active", "running")


def test_get_unit_state_dbus_error_returns_empty(qapp):
    from PyQt6.QtDBus import QDBusConnection, QDBusMessage
    mock_iface = MagicMock()
    err = MagicMock()
    err.type.return_value = QDBusMessage.MessageType.ErrorMessage
    mock_iface.call.return_value = err
    with patch("aget_state_tray.QDBusInterface", return_value=mock_iface):
        assert get_unit_state(QDBusConnection.sessionBus()) == ("", "")


def test_systemctl_run_invokes_no_block():
    with patch("aget_state_tray.subprocess.run") as run:
        run.return_value = MagicMock(returncode=0, stderr="")
        systemctl_run("stop")
    run.assert_called_once_with(
        ["systemctl", "--user", "--no-block", "stop", "llama-server.service"],
        capture_output=True, text=True, timeout=5,
    )


def test_get_main_pid_reads_service_property(qapp):
    from PyQt6.QtDBus import QDBusConnection, QDBusMessage
    from aget_state_tray import get_main_pid, SERVICE_IFACE
    reply = MagicMock()
    reply.type.return_value = QDBusMessage.MessageType.ReplyMessage
    reply.arguments.return_value = [4321]
    mock_iface = MagicMock()
    mock_iface.call.return_value = reply
    with patch("aget_state_tray.QDBusInterface", return_value=mock_iface):
        assert get_main_pid(QDBusConnection.sessionBus()) == 4321
    assert mock_iface.call.call_args[0][1] == SERVICE_IFACE


def test_get_main_pid_dbus_error_returns_zero(qapp):
    from PyQt6.QtDBus import QDBusConnection, QDBusMessage
    from aget_state_tray import get_main_pid
    err = MagicMock()
    err.type.return_value = QDBusMessage.MessageType.ErrorMessage
    mock_iface = MagicMock()
    mock_iface.call.return_value = err
    with patch("aget_state_tray.QDBusInterface", return_value=mock_iface):
        assert get_main_pid(QDBusConnection.sessionBus()) == 0


def _make_tray(qapp):
    with patch("aget_state_tray.get_unit_state", return_value=("inactive", "dead")), \
         patch.object(Tray, "_subscribe"), \
         patch("aget_state_tray.QDBusConnection"):
        return Tray()


def test_tray_running_starts_timer(qapp):
    tray = _make_tray(qapp)
    with patch("aget_state_tray.read_vram", return_value=(14.3, 15.9)), \
         patch("aget_state_tray.get_main_pid", return_value=4321), \
         patch("aget_state_tray.Tray._current_display_name", return_value="m"):
        tray._apply_state(VisualState.RUNNING)
    assert tray.vram_timer.isActive()
    assert tray._main_pid == 4321
    tray.app.quit()


def test_tray_stopped_stops_timer(qapp):
    tray = _make_tray(qapp)
    tray._apply_state(VisualState.STOPPED)
    assert not tray.vram_timer.isActive()
    assert tray._main_pid == 0
    tray.app.quit()


def test_tray_click_running_issues_stop(qapp):
    from PyQt6.QtWidgets import QSystemTrayIcon
    tray = _make_tray(qapp)
    with patch("aget_state_tray.get_unit_state", return_value=("active", "running")), \
         patch("aget_state_tray.systemctl_run") as run:
        tray._on_activated(QSystemTrayIcon.ActivationReason.Trigger)
    run.assert_called_once_with("stop")
    tray.app.quit()


def test_tray_click_transition_ignored(qapp):
    from PyQt6.QtWidgets import QSystemTrayIcon
    tray = _make_tray(qapp)
    with patch("aget_state_tray.get_unit_state", return_value=("activating", "start")), \
         patch("aget_state_tray.systemctl_run") as run:
        tray._on_activated(QSystemTrayIcon.ActivationReason.Trigger)
    run.assert_not_called()
    tray.app.quit()


def test_rebuild_menu_lists_models_checks_current(qapp, tmp_path):
    tray = _make_tray(qapp)
    cfg = Config(models_dir=tmp_path)
    (tmp_path / "a.gguf").touch()
    (tmp_path / "b.gguf").touch()
    with patch("aget_state_tray.load_config", return_value=cfg), \
         patch("aget_state_tray.get_unit_state", return_value=("inactive", "dead")), \
         patch("aget_state_tray.current_model", return_value=str(tmp_path / "b.gguf")):
        tray._rebuild_menu()
    labels = [a.text() for a in tray.menu.actions() if a.isCheckable()]
    assert labels == ["a", "b"]
    checked = [a.text() for a in tray.menu.actions() if a.isCheckable() and a.isChecked()]
    assert checked == ["b"]
    tray.app.quit()


def test_rebuild_menu_empty_shows_disabled_entry(qapp, tmp_path):
    tray = _make_tray(qapp)
    cfg = Config(models_dir=tmp_path / "empty")
    with patch("aget_state_tray.load_config", return_value=cfg), \
         patch("aget_state_tray.get_unit_state", return_value=("inactive", "dead")), \
         patch("aget_state_tray.current_model", return_value=""):
        tray._rebuild_menu()
    texts = [a.text() for a in tray.menu.actions()]
    assert any("No models found" in t for t in texts)
    tray.app.quit()


def test_select_model_writes_env_and_restarts_when_running(qapp, tmp_path):
    tray = _make_tray(qapp)
    cfg = Config(models_dir=tmp_path, default_args="--port 8080")
    (tmp_path / "m.gguf").touch()
    with patch("aget_state_tray.load_config", return_value=cfg), \
         patch("aget_state_tray.get_unit_state", return_value=("active", "running")), \
         patch("aget_state_tray.write_env") as wenv, \
         patch("aget_state_tray.systemctl_run") as run:
        tray._select_model("m.gguf")
    wenv.assert_called_once_with(CURRENT_ENV, str(tmp_path / "m.gguf"), "--port 8080", "")
    run.assert_called_once_with("restart")
    tray.app.quit()


def test_select_model_stopped_writes_env_no_restart(qapp, tmp_path):
    tray = _make_tray(qapp)
    cfg = Config(models_dir=tmp_path)
    with patch("aget_state_tray.load_config", return_value=cfg), \
         patch("aget_state_tray.get_unit_state", return_value=("inactive", "dead")), \
         patch("aget_state_tray.write_env"), \
         patch("aget_state_tray.systemctl_run") as run:
        tray._select_model("m.gguf")
    run.assert_not_called()
    tray.app.quit()


def test_select_model_auto_restart_restarts(qapp, tmp_path):
    # A crash-looping unit (activating/auto-restart -> FAILED) must restart so
    # the new model is picked up instead of the old crash command.
    tray = _make_tray(qapp)
    cfg = Config(models_dir=tmp_path)
    with patch("aget_state_tray.load_config", return_value=cfg), \
         patch("aget_state_tray.get_unit_state", return_value=("activating", "auto-restart")), \
         patch("aget_state_tray.write_env"), \
         patch("aget_state_tray.systemctl_run") as run:
        tray._select_model("m.gguf")
    run.assert_called_once_with("restart")
    tray.app.quit()


def test_select_model_clean_failed_no_restart(qapp, tmp_path):
    # A cleanly failed unit is not running; just stage the new model, no restart.
    tray = _make_tray(qapp)
    cfg = Config(models_dir=tmp_path)
    with patch("aget_state_tray.load_config", return_value=cfg), \
         patch("aget_state_tray.get_unit_state", return_value=("failed", "failed")), \
         patch("aget_state_tray.write_env"), \
         patch("aget_state_tray.systemctl_run") as run:
        tray._select_model("m.gguf")
    run.assert_not_called()
    tray.app.quit()


def test_on_properties_changed_updates_state(qapp):
    # The @pyqtSlot signature is the most brittle Qt detail; exercise the slot
    # directly and confirm it re-reads state and applies it.
    tray = _make_tray(qapp)
    with patch("aget_state_tray.get_unit_state", return_value=("active", "running")), \
         patch("aget_state_tray.read_vram", return_value=None), \
         patch("aget_state_tray.get_main_pid", return_value=4321), \
         patch("aget_state_tray.Tray._current_display_name", return_value="m"):
        tray._on_properties_changed("", {}, [])
    assert tray._state == VisualState.RUNNING
    tray.app.quit()
