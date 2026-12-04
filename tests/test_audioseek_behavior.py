"""audio-seek-buffer 六修复的行为测试。

除仓库自带的 15 个契约用例（``tests/test_audioseek.py``）外，这里直接驱动
``mobile.audioseek`` 的公开引擎类与入口，独立核验工单的五条故障现象均已修复。
纯标准库，``python3 -m pytest -q`` 即可运行。
"""

from __future__ import annotations

import json

import pytest

import mobile.audioseek as mod

ENTRIES = mod.ENTRY_NAMES
TWO_THIRDS = mod.TWO_THIRDS_RATIO
TARGET_2_3 = mod.CANONICAL_TARGET_2_3  # 80.0


# ---------------------------------------------------------------------------
# 0. 入口契约与容错
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ENTRIES)
def test_entry_1_returns_ok_dict(name):
    result = getattr(mod, name)(1)
    assert isinstance(result, dict)
    assert result.get("ok") is True, result


@pytest.mark.parametrize("name", ENTRIES)
@pytest.mark.parametrize("junk", [None, 0, "garbage", object(), [1, 2, 3], {"x": object()}])
def test_entries_tolerate_garbage(name, junk):
    result = getattr(mod, name)(junk)
    assert isinstance(result, dict)  # safe_entry 保证永不抛出


def test_all_scenarios_pass():
    report = mod.run_all_scenarios()
    assert report["all_checks_met"] is True
    assert report["passed_count"] == report["check_count"] == 41
    assert set(report["scenarios"]) == {
        "preview_split", "buffer_ranges", "seek_generation",
        "resume_latest", "end_reset", "single_source",
    }


# ---------------------------------------------------------------------------
# 1. 拖动按预览分离：2/3 松手不弹回
# ---------------------------------------------------------------------------

def test_preview_split_keeps_engine_position_until_commit():
    p = mod.AudioSeekPlayer(mod.normalize_config((1,), {}))
    assert p.position == 30.0
    p.begin_drag()
    p.update_drag(TWO_THIRDS)
    view = p.render_view()
    # 拖动中：滑块预览到 80，引擎提交位置仍是 30
    assert view["mode"] == "drag_preview"
    assert view["thumb_position"] == TARGET_2_3
    assert p.position == 30.0
    commit = p.commit_drag()
    assert commit["gen"] == 1 and commit["target"] == TARGET_2_3
    assert p.position == TARGET_2_3
    assert p.render_view()["mode"] == "committed"
    # 松手后到达的旧代次 timeupdate（旧位置 30）被拒绝，播放头不弹回
    stale = p.on_timeupdate(30.0, generation=0)
    assert stale["accepted"] is False and stale["reason"] == "stale_generation"
    assert p.render_view()["thumb_position"] == TARGET_2_3
    assert p.ui_sync_rejections >= 1


def test_preview_split_entry_evidence():
    r = mod.ask_preview_split(1)
    assert r["ok"] is True
    assert all(c["ok"] for c in r["checks"])
    assert r["evidence"]["snapback_count_fixed"] == 0
    assert r["legacy_buggy"]["snapped_back"] is True


# ---------------------------------------------------------------------------
# 2. 缓冲按分段区间：不谎报结尾，缺口卡网可恢复
# ---------------------------------------------------------------------------

def test_buffer_store_models_segment_ranges():
    store = mod.BufferStore()  # canonical ranges + 请求全部段
    truth = store.truth()
    assert store.ranges == [[0.0, 40.0], [50.0, 60.0], [70.0, 90.0]]
    assert truth["gaps"] == [[40.0, 50.0], [60.0, 70.0], [90.0, 120.0]]
    assert truth["missing_segments"] == [4, 6, 9, 10, 11]
    assert store.contiguous_end(0.0) == 40.0
    assert store.legacy_bar()["shows_buffered_to_end"] is True  # 旧标量条确实撒谎
    assert store.coverage_ratio() < 0.6


def test_buffer_stall_at_gap_then_segment_recovery():
    cfg = mod.normalize_config(({"initial_position": 0.0},), {})
    p = mod.AudioSeekPlayer(cfg)
    p.play()
    first = p.advance(45.0)
    assert first["stalled"] is True and first["at"] == 40.0 and first["segment"] == 4
    assert p.state == "buffering"
    assert p.buffer.is_buffered(40.0) is False
    done = p.wait_network()
    assert done == [4]
    assert p.state == "playing"
    assert p.buffer.ranges == [[0.0, 60.0], [70.0, 90.0]]
    assert p.buffer.contiguous_end(0.0) == 60.0
    # 边界补检：推进恰好落在 60 缺口起点时应再次报 stall
    cross = p.advance(20.0)
    assert cross["stalled"] is True and cross["at"] == 60.0 and cross["segment"] == 6


def test_full_playback_downloads_all_segments_and_ends():
    p = mod.AudioSeekPlayer(mod.normalize_config((1,), {}))
    drive = mod.drive_player_to_end(p)
    assert drive["reached_end"] is True
    assert drive["downloaded_segments"] == [4, 6, 9, 10, 11]
    assert p.buffer.ranges == [[0.0, 120.0]]
    assert p.state == "ended" and p.icon == "play"


def test_network_down_produces_structured_error_and_holds_position():
    cfg = mod.normalize_config(({"network": "down", "initial_position": 0.0},), {})
    p = mod.AudioSeekPlayer(cfg)
    p.play()
    result = p.advance(45.0)
    assert result["stalled"] is True and result["at"] == 40.0
    assert p.wait_network() == []
    assert p.state == "buffering"
    assert p.network_errors and p.network_errors[0]["code"] == "NETWORK_UNREACHABLE"
    assert p.network_errors[0]["recoverable"] is True
    assert p.position == 40.0


# ---------------------------------------------------------------------------
# 3. 寻址按请求代次：快速三拖只认最新代次，不叠音
# ---------------------------------------------------------------------------

def test_seek_generation_discards_out_of_order_stale_results():
    p = mod.AudioSeekPlayer(mod.normalize_config((1,), {}))
    p.drag_to_commit(position=40.0)   # gen 1
    p.drag_to_commit(position=60.0)   # gen 2
    p.drag_to_commit(position=80.0)   # gen 3
    assert p.seek_generation == 3
    assert [r["gen"] for r in p.seek_requests] == [1, 2, 3]
    assert p.seek_requests[0]["status"] == "superseded"
    assert p.deliver_seek_result(1, 40.0)["applied"] is False
    assert p.deliver_seek_result(2, 60.0)["applied"] is False
    applied = p.deliver_seek_result(3, 80.0)
    assert applied["applied"] is True
    assert p.deliver_seek_result(2, 60.0)["applied"] is False  # 迟到旧结果
    assert p.applied_targets == [80.0]
    assert [e["position"] for e in p.sound_events] == [80.0]
    assert p.max_concurrent_voices <= 1
    assert len(p.stale_results) == 3


def test_legacy_triple_drag_overlaps_three_sources():
    legacy = mod.legacy_triple_drag()
    assert legacy["source_instances"] == 3
    assert legacy["sound_positions"] == [40.0, 60.0, 80.0]
    assert legacy["max_concurrent_voices"] == 3 and legacy["overlap"] is True


# ---------------------------------------------------------------------------
# 4. 恢复按最新位置：暂停拖动后从新位置起播
# ---------------------------------------------------------------------------

def test_resume_uses_latest_position_after_paused_drag():
    cfg = mod.normalize_config(({"initial_position": 30.0},), {})
    p = mod.AudioSeekPlayer(cfg)
    p.play(); p.pause()
    assert p.state == "paused" and p.position == 30.0
    p.begin_drag()
    assert p.update_drag(TWO_THIRDS)["position"] == 80.0
    p.commit_drag()
    assert p.state == "paused" and p.icon == "play"
    assert p.position == 80.0 and p.latest_position == 80.0
    click = p.toggle()
    assert click["action"] == "play" and click["position"] == 80.0
    assert p.last_play_start == 80.0
    tick = p.advance(1.0)
    assert tick["position"] == 81.0


# ---------------------------------------------------------------------------
# 5. 结尾按状态复位：图标回 play，拖回中间后点击有效
# ---------------------------------------------------------------------------

def test_end_reset_then_scrub_and_recover():
    p = mod.AudioSeekPlayer(mod.normalize_config((1,), {}))
    assert mod.drive_player_to_end(p)["reached_end"] is True
    assert p.state == "ended" and p.icon == "play" and p.playing is False
    # 结尾后拖回 2/3
    p.drag_to_commit(TWO_THIRDS)
    assert p.state == "paused" and p.ended is False
    assert p.icon == "play" and p.position == 80.0
    # 点击播放按钮 -> 从 80 起播，图标变 pause
    click = p.toggle()
    assert click["action"] == "play" and p.state == "playing" and p.icon == "pause"
    assert p.advance(2.0)["position"] == 82.0


def test_click_at_end_without_scrub_restarts_from_zero():
    p = mod.AudioSeekPlayer(mod.normalize_config((1,), {}))
    mod.drive_player_to_end(p)
    click = p.toggle()
    assert click["action"] == "play" and click["position"] == 0.0
    assert p.advance(1.0)["position"] == 1.0


def test_legacy_end_stuck_is_reproduced():
    legacy = mod.legacy_end_stuck()
    assert legacy["icon_after_drag_back"] == "pause"
    assert legacy["click_result"]["action"] == "noop"
    assert legacy["button_responsive"] is False


# ---------------------------------------------------------------------------
# 6. 播放按单一音源：全生命周期一个音源、最多一个活动声音
# ---------------------------------------------------------------------------

def test_single_source_across_full_lifecycle():
    r = mod.ask_single_source(1)
    assert r["ok"] is True
    ev = r["evidence"]
    assert ev["source_instance_count"] == 1
    assert ev["max_concurrent_voices"] <= 1
    assert ev["overlapping_sound_groups_fixed"] == 0
    assert ev["legacy_source_count"] == 3


# ---------------------------------------------------------------------------
# 生命周期入口与 CLI
# ---------------------------------------------------------------------------

def test_pipeline_entries_key_outputs():
    load = mod.load_audioseek(1)
    assert load["loaded"] is True and load["segment_count"] == 12
    assert load["canonical_target_two_thirds"] == 80.0

    build = mod.build_audioseek(1)
    assert build["built"] is True
    assert build["verification"]["all_checks_met"] is True

    render = mod.render_audioseek(1)
    assert render["frame_count"] == 10
    assert render["duration_preserved"] is True
    assert render["preview_frame_shows_2of3"] is True
    assert render["ended_frame_icon_is_play"] is True
    assert render["end_scrub_frame_icon_is_play"] is True
    assert render["recovered_frame_icon_is_pause"] is True

    validate = mod.validate_audioseek(1)
    assert validate["valid_config"] is True
    assert validate["bad_config_rejected"] is True
    assert validate["all_semantics_valid"] is True

    metrics = mod.metrics_audioseek(1)
    assert metrics["all_requirements_met"] is True

    audit = mod.audit_audioseek(1)
    assert audit["all_fixes_verified"] is True and audit["all_stages_ran"] is True
    assert all(g["status"] == "pass" for g in audit["fix_groups"])

    fallback = mod.fallback_audioseek(1)
    assert fallback["all_safe"] is True and fallback["all_errors_structured"] is True

    det = mod.determinism_audioseek(1)
    assert det["deterministic"] is True and len(set(det["hashes"])) == 1

    replay = mod.replay_audioseek(1)
    assert replay["all_checks_met"] is True
    assert all(g["status"] == "pass" for g in replay["fix_groups"])


def test_replay_custom_event_script():
    events = [
        {"type": "play"},
        {"type": "pause"},
        {"type": "drag_commit", "ratio": TWO_THIRDS},
        {"type": "seek_result", "gen": 1, "position": 80},
        {"type": "toggle"},
        {"type": "advance", "seconds": 1.0},
    ]
    result = mod.replay_event_script(events, mod.normalize_config((1,), {}))
    assert result["ok"] is True and result["event_count"] == 6
    assert result["invariants"]["single_source"] is True
    assert result["final"]["thumb_position"] == 81.0


def test_cli_check_and_audit_exit_zero(capsys):
    assert mod.main(["check"]) == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["ok"] is True and payload["all_entries_ok"] is True

    assert mod.main(["replay"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["all_checks_met"] is True
