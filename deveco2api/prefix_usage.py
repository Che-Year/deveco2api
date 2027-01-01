"""按会话比较连续请求的输入前缀，仅保留有限数量的分块指纹。"""
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import blake2b
import json


def _encode(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _fingerprint(data: bytes) -> bytes:
    return blake2b(data, digest_size=16).digest()


@dataclass(frozen=True)
class PrefixSample:
    sequence: int
    key: bytes
    blocks: bytes
    size: int
    width: int
    percent: float | None


class PrefixMeter:
    """比较实际转发的工具和消息。不同 agent、模型或会话各自维护历史。"""

    def __init__(self):
        self.history: OrderedDict[bytes, PrefixSample] = OrderedDict()
        self.sequence = 0
        self.latest = None

    def sample(self, request, original: dict, body: dict) -> PrefixSample:
        headers = request.headers
        metadata = original.get("metadata")
        user = metadata.get("user_id") if isinstance(metadata, dict) else None
        identity = (original.get("session_id") or headers.get("x-session-id")
                    or headers.get("session_id") or headers.get("x-session-affinity")
                    or original.get("prompt_cache_key") or user or original.get("user"))
        if not identity:
            # 全局复用的上游 Session-Id 不代表同一对话。以首条用户输入区分匿名会话。
            identity = next((m for m in body["messages"] if m["role"] == "user"), body["messages"][:1])
        key = _fingerprint(_encode([request.url.path, headers.get("user-agent"), body["model"], identity]))
        data = _encode([body.get("tools", []), body.get("tool_choice")]) + b"\n"
        data += b"\n".join(_encode(message) for message in body["messages"])
        # 块长随输入容量按档位增长，单份样本最多 4096 个指纹。
        width = 64
        while width * 4096 < len(data):
            width *= 2
        blocks = b"".join(_fingerprint(data[i:i+width]) for i in range(0, len(data), width))
        previous = self.history.get(key)
        percent = None
        if previous:
            matched = 0
            for offset in range(0, len(previous.blocks), 16):
                end = min(previous.size, matched + previous.width)
                if end > len(data):
                    break
                if width == previous.width and end % width == 0:
                    current = blocks[offset:offset+16]
                else:
                    current = _fingerprint(data[matched:end])
                if current != previous.blocks[offset:offset+16]:
                    break
                matched = end
            percent = round(100 * matched / len(data), 1)
        self.sequence += 1
        return PrefixSample(self.sequence, key, blocks, len(data), width, percent)

    def complete(self, sample: PrefixSample):
        previous = self.history.get(sample.key)
        if previous and previous.sequence > sample.sequence:
            return
        self.history[sample.key] = sample
        self.history.move_to_end(sample.key)
        if len(self.history) > 128:
            self.history.popitem(last=False)
        self.latest = sample.percent
