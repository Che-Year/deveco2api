# -*- coding: utf-8 -*-
"""本地请求监控：只记必要指标，不落正文、工具参数、凭据或原始错误。

- 每条逻辑请求（一次 /v1/messages 或 /v1/chat/completions 下游调用，不论上游重试/刷新了几次）
  只产生一条明细，最多保留 1000 条（超出淘汰最旧）。
- 按本地自然日归档：汇总保留最近 30 天（含今天）。跨午夜以请求结束时所在本地日期记账。
- 落盘为单个 JSON 文件，原子替换写入；任何存储异常都被吞掉，绝不影响推理请求。
- 耗时用单调时钟（注入 ``monotonic`` / ``now`` 便于测试）；TTFT 从请求进入网关到第一条
  非空内容增量（role 帧、心跳、纯 usage 帧不计）；生成速率 = 可核验输出 token ÷ 生成时长；
  分母为 0 或缺少可靠计时/用量时为 None（界面显示“—”）。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Optional

from .usage import USAGE_FIELDS

MAX_DETAIL_RECORDS = 1000
RETENTION_DAYS = 30
SCHEMA_VERSION = 1

# 终态：正常完成 / 客户端中断（连接中断/取消） / 上游错误（HTTP、协议、截断、校验失败）
STATUS_COMPLETED = "completed"
STATUS_INTERRUPTED = "interrupted"
STATUS_ERROR = "error"

# 面向界面的错误分类（只存分类键，不存原始错误文本，避免泄漏上游/凭据）
ERROR_CATEGORIES = (
    "auth_failed",
    "rate_limited",
    "upstream_http",
    "upstream_timeout",
    "upstream_disconnected",
    "upstream_protocol",
    "tool_arguments",
    "conversion_failed",
    "stream_error",
    "unknown",
)


def classify_http_status(status: int) -> str:
    if status == 429:
        return "rate_limited"
    if status == 401:
        return "auth_failed"
    return "upstream_http"


def _day_str(value: date) -> str:
    return value.isoformat()


def _empty_day(day: str) -> dict[str, Any]:
    return {
        "date": day,
        "requests": 0,
        "completed": 0,
        "interrupted": 0,
        "errors": 0,
        "usage_reported": 0,
        "usage_unreported": 0,
        "usage_incomplete": 0,
        "input_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "output_tokens": 0,
        "cache_hit_rate": None,
        "estimated_requests": 0,
    }


def _add_complete_stats(bucket: dict[str, Any], usage: dict[str, Any]) -> None:
    for key in USAGE_FIELDS:
        bucket[key] = int(bucket.get(key, 0)) + max(0, int(usage.get(key) or 0))


@dataclass
class RequestOutcome:
    """网关在请求终态时提交给监控的客观事实（由路由组装，监控只负责归一与落盘）。"""

    protocol: str
    model: str
    status: str
    error_category: Optional[str] = None
    usage: Optional[dict[str, Any]] = None  # 原始上游 usage；None 表示未上报
    estimated_input_tokens: int = 0
    ttft_seconds: Optional[float] = None
    duration_seconds: Optional[float] = None
    generation_seconds: Optional[float] = None
    first_token_at: Optional[float] = None
    finished_at: Optional[float] = None
    started_at: Optional[float] = None
    stream: bool = False
    estimated_tokens: bool = False
    output_estimated_tokens: Optional[int] = None  # 上游未给 usage 时客户端侧会用的估算输出量（仅供标注）
    streaming: bool = False  # 是否为流式下游请求
    input_is_estimate: bool = False  # OpenAI 路径上游只给了输出数，输入是本地估算回填


class MonitorStore:
    """监控数据的唯一读写入口；独立于路由与推理路径。"""

    def __init__(
        self,
        path: str | Path,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = datetime.now,
    ):
        self.path = Path(path)
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._lock = threading.RLock()
        self._loaded = False
        self._details: list[dict[str, Any]] = []
        self._daily: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self.last_storage_error: str = ""
        self.storage_failures = 0
        self._closed = False

    # ------------------------------------------------------------------ 持久化
    def _load_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            if not self.path.exists():
                return
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("monitor file root is not an object")
            details = raw.get("details")
            daily = raw.get("daily")
            self._details = [d for d in details if isinstance(d, dict)] if isinstance(details, list) else []
            self._daily = {str(k): v for k, v in daily.items() if isinstance(v, dict)} if isinstance(daily, dict) else {}
            self._seq = int(raw.get("seq") or 0)
        except Exception as exc:  # 损坏的文件：从空状态开始，不覆盖原文件直到下次写入
            self._details = []
            self._daily = {}
            self.last_storage_error = f"load_failed: {type(exc).__name__}"
        # 重启后也执行一次保留策略
        self._prune_locked()

    def _prune_locked(self) -> None:
        today = self._wall_clock().date()
        cutoff = date.fromordinal(today.toordinal() - (RETENTION_DAYS - 1))
        keep_days = []
        for key in list(self._daily):
            try:
                d = date.fromisoformat(key)
            except ValueError:
                self._daily.pop(key, None)
                continue
            if d < cutoff or d > today:
                self._daily.pop(key, None)
            else:
                keep_days.append(key)
        if len(self._details) > MAX_DETAIL_RECORDS:
            self._details = self._details[-MAX_DETAIL_RECORDS:]

    def _persist_locked(self) -> None:
        """原子写入；任何失败只记录在 last_storage_error，不向外抛。"""
        if self._closed:
            return
        payload = {"version": SCHEMA_VERSION, "seq": self._seq, "daily": self._daily, "details": self._details}
        tmp_name = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=str(self.path.parent), prefix=self.path.name + ".", suffix=".tmp", delete=False
            ) as tmp:
                tmp_name = tmp.name
                json.dump(payload, tmp, ensure_ascii=False, separators=(",", ":"))
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_name, self.path)
            self.last_storage_error = ""
            tmp_name = None
        except Exception as exc:
            self.storage_failures += 1
            self.last_storage_error = f"write_failed: {type(exc).__name__}"
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    # ------------------------------------------------------------------ 写入
    def now_mono(self) -> float:
        return self._monotonic()

    def record(self, outcome: RequestOutcome) -> Optional[dict[str, Any]]:
        """记录一条终态请求；存储异常不外抛。返回写入的明细（内存视图）。"""
        try:
            with self._lock:
                self._load_locked()
                entry = self._build_entry_locked(outcome)
                self._details.append(entry)
                if len(self._details) > MAX_DETAIL_RECORDS:
                    self._details = self._details[-MAX_DETAIL_RECORDS:]
                day_key = entry["finished_at"][:10]
                bucket = self._daily.setdefault(day_key, _empty_day(day_key))
                bucket["requests"] += 1
                if entry["status"] == STATUS_COMPLETED:
                    bucket["completed"] += 1
                elif entry["status"] == STATUS_INTERRUPTED:
                    bucket["interrupted"] += 1
                else:
                    bucket["errors"] += 1
                if entry["usage_complete"]:
                    bucket["usage_reported"] += 1
                    _add_complete_stats(bucket, entry["usage"])
                    bucket["cache_hit_rate"] = self._hit_rate(bucket)
                elif entry["usage_reported"]:
                    bucket["usage_incomplete"] += 1
                else:
                    bucket["usage_unreported"] += 1
                if entry["usage_estimated"]:
                    bucket["estimated_requests"] = int(bucket.get("estimated_requests", 0)) + 1
                self._prune_locked()
                self._persist_locked()
                return entry
        except Exception as exc:  # 双保险：监控绝不拖垮推理
            self.storage_failures += 1
            self.last_storage_error = f"record_failed: {type(exc).__name__}"
            return None

    @staticmethod
    def _hit_rate(bucket: dict[str, Any]) -> Optional[float]:
        total_in = bucket["input_tokens"] + bucket["cache_read_input_tokens"] + bucket["cache_creation_input_tokens"]
        if total_in <= 0:
            return None
        return round(bucket["cache_read_input_tokens"] / total_in, 4)

    def _build_entry_locked(self, outcome: RequestOutcome) -> dict[str, Any]:
        self._seq += 1
        mono_now = outcome.finished_at if outcome.finished_at is not None else self._monotonic()
        wall_now = self._wall_clock()
        # 明细保留起点/终点本地时刻；归档日汇总以请求结束时的本地自然日为准：
        # 开始于 23:59:58、结束于 00:00:01 的请求归入新的一天。
        end_dt = wall_now
        if outcome.started_at is not None and mono_now >= outcome.started_at:
            try:
                start_dt = datetime.fromtimestamp(wall_now.timestamp() - (mono_now - outcome.started_at), tz=wall_now.tzinfo)
                if wall_now.tzinfo is None:
                    start_dt = start_dt.replace(tzinfo=None)
            except (OverflowError, OSError, ValueError):
                start_dt = end_dt
        else:
            start_dt = end_dt

        normalized = None
        if outcome.usage is not None:
            from .usage import normalize_monitor_usage

            normalized = normalize_monitor_usage(outcome.usage)

        ttft = outcome.ttft_seconds
        if ttft is not None and not _finite_nonneg(ttft):
            ttft = None
        duration = outcome.duration_seconds
        if duration is None and outcome.started_at is not None:
            duration = max(0.0, mono_now - outcome.started_at)
        if duration is not None and not _finite_nonneg(duration):
            duration = None
        generation = outcome.generation_seconds
        if generation is not None and not _finite_nonneg(generation):
            generation = None

        # 生成速率：仅当输出 token 是上游可核验值、生成时长 > 0 时给出。
        # 输出 token 为 0 时速率恒为 0（分母为正的前提成立）；中断/出错的请求不给速率。
        reported_output = False
        reported_output_value = 0
        reported_prompt = False
        if isinstance(outcome.usage, dict) and outcome.usage:
            raw_out = outcome.usage.get("completion_tokens") if "completion_tokens" in outcome.usage else outcome.usage.get("output_tokens")
            if type(raw_out) is int and raw_out >= 0:
                reported_output = True
                reported_output_value = raw_out
            reported_prompt = "prompt_tokens" in outcome.usage or "input_tokens" in outcome.usage
        tokens_per_second: Optional[float] = None
        if outcome.status == STATUS_COMPLETED and reported_output and generation is not None and generation > 0:
            tokens_per_second = round(reported_output_value / generation, 3)

        # 写盘/展示口径：usage 缺失或只有一半时，展示层用估算补齐并明确标注“估算”；
        # 汇总统计仍只累加 usage_complete 的记录（见 record）。
        usage_view = {
            "input_tokens": normalized["input_tokens"] if normalized else 0,
            "cache_read_input_tokens": normalized["cache_read_input_tokens"] if normalized else 0,
            "cache_creation_input_tokens": normalized["cache_creation_input_tokens"] if normalized else 0,
            "output_tokens": normalized["output_tokens"] if normalized else 0,
            "prompt_tokens": normalized["prompt_tokens"] if normalized else 0,
        }
        output_estimated: Optional[bool] = None
        if not reported_output and outcome.output_estimated_tokens is not None and outcome.status != STATUS_INTERRUPTED:
            usage_view["output_tokens"] = max(0, int(outcome.output_estimated_tokens))
            output_estimated = True
        elif reported_output:
            output_estimated = False
        input_estimated: Optional[bool] = None
        if reported_prompt and outcome.input_is_estimate:
            usage_view["input_tokens"] = max(0, normalized["prompt_tokens"] if normalized else 0)
            input_estimated = True
        elif reported_prompt:
            input_estimated = False
        elif outcome.estimated_input_tokens:
            # 上游完全没上报输入（例如只在网关报错/被取消）：展示层用本地估算回填并标注
            usage_view["input_tokens"] = max(0, int(outcome.estimated_input_tokens))
            usage_view["prompt_tokens"] = usage_view["input_tokens"]
            input_estimated = True
        usage_reported = normalized is not None
        usage_complete = bool(normalized is not None and normalized.get("complete")) and not outcome.input_is_estimate
        usage_estimated = bool(not usage_complete and (input_estimated or output_estimated))
        # 仅在模型/协议名等非敏感维度上截断，绝不存入正文/参数/原始错误
        entry: dict[str, Any] = {
            "seq": self._seq,
            "started_at": start_dt.isoformat(timespec="seconds"),
            "finished_at": end_dt.isoformat(timespec="seconds"),
            "protocol": "anthropic" if outcome.protocol == "anthropic" else "openai",
            "model": str(outcome.model or "")[:160],
            "status": outcome.status if outcome.status in (STATUS_COMPLETED, STATUS_INTERRUPTED, STATUS_ERROR) else STATUS_ERROR,
            "error_category": (outcome.error_category if outcome.error_category in ERROR_CATEGORIES else "unknown")
            if outcome.status == STATUS_ERROR
            else None,
            "stream": bool(outcome.stream),
            "ttft_ms": None if ttft is None else round(ttft * 1000.0, 1),
            "duration_ms": None if duration is None else round(duration * 1000.0, 1),
            "generation_ms": None if generation is None else round(generation * 1000.0, 1),
            "output_estimated": output_estimated,
            "input_estimated": input_estimated,
            "usage_estimated": usage_estimated,
            "timing_reliable": bool(duration is not None),
            "estimated_tokens": bool(outcome.estimated_tokens),
            "tokens_per_second": tokens_per_second,
            "usage_reported": usage_reported,
            "usage_complete": usage_complete,
            "usage": usage_view,
        }
        return entry

    def clear(self) -> bool:
        """清空明细与日汇总（保留文件本身）。失败返回 False，不抛。"""
        try:
            with self._lock:
                self._load_locked()
                if self._closed:
                    return False
                previous = self._details, self._daily
                self._details, self._daily = [], {}
                self._persist_locked()
                if self.last_storage_error:
                    self._details, self._daily = previous
                    return False
                return True
        except Exception as exc:
            self.storage_failures += 1
            self.last_storage_error = f"clear_failed: {type(exc).__name__}"
            return False

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def reload(self) -> None:
        """测试/多进程场景：丢弃内存视图并重新读盘。"""
        with self._lock:
            self._loaded = False
            self._details = []
            self._daily = {}
            self._seq = 0
            self.last_storage_error = ""
            self._load_locked()

    # ------------------------------------------------------------------ 读取
    def snapshot(self, *, days: int = 7, status: Optional[str] = None, model: Optional[str] = None,
                 limit: int = MAX_DETAIL_RECORDS, offset: int = 0) -> dict[str, Any]:
        """生成监控页所需的完整视图：今日/趋势/可筛明细。任何异常都降级为空视图而不是 500。"""
        with self._lock:
            self._load_locked()
            today = self._wall_clock().date()
            offset = max(0, int(offset or 0))
            limit = max(1, min(MAX_DETAIL_RECORDS, int(limit or MAX_DETAIL_RECORDS)))
            # 每日汇总：无论是否当天有请求都补齐 0 值，趋势图 x 轴连续
            summary_days: list[dict[str, Any]] = []
            for delta in range(RETENTION_DAYS):
                d = date.fromordinal(today.toordinal() - delta)
                key = _day_str(d)
                stored = self._daily.get(key)
                bucket = dict(stored) if stored else _empty_day(key)
                bucket["cache_hit_rate"] = self._hit_rate(bucket) if stored else None
                summary_days.append(bucket)
            today_bucket = summary_days[0]
            requested_days = 30 if int(days or 7) >= 30 else 7
            trend = list(reversed(summary_days[:requested_days]))  # 时间升序：左侧最早

            filtered: list[dict[str, Any]] = []
            models: set[str] = set()
            for entry in reversed(self._details):  # 时间倒序（最新在前）
                models.add(str(entry.get("model", "")))
                if status and entry.get("status") != status:
                    continue
                if model and entry.get("model") != model:
                    continue
                filtered.append(entry)
            page = filtered[offset: offset + limit]
            return {
                "today": today_bucket,
                "trend_days": requested_days,
                "trend": trend,
                "records": page,
                "total_records": len(filtered),
                "all_records": len(self._details),
                "models": sorted(m for m in models if m),
                "statuses": [STATUS_COMPLETED, STATUS_INTERRUPTED, STATUS_ERROR],
                "retention": {"days": RETENTION_DAYS, "max_records": MAX_DETAIL_RECORDS},
                "storage_error": self.last_storage_error or None,
                "storage_path": str(self.path),
            }


def _finite_nonneg(value: Any) -> bool:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return False
    import math

    return math.isfinite(f) and f >= 0


def default_data_dir() -> Path:
    """用户数据目录：macOS ~/Library/Application Support/DevEco2API，Windows %APPDATA%/DevEco2API，其他 ~/.local/share/deveco2api。

    测试/脚本应显式传入临时目录（create_app 第二参数或 DEVECO2API_DATA_DIR），不要写入真实用户数据。
    """
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif os.name == "nt":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / "DevEco2API"


def default_monitor_path(config_path: str | Path) -> Path:
    """默认监控历史文件路径（用户数据目录下的 monitor-history.json）。"""
    override = os.environ.get("DEVECO2API_DATA_DIR")
    if override:
        return Path(override).expanduser() / "monitor-history.json"
    return default_data_dir() / "monitor-history.json"
