"""给本机 npm 版 DSH 的会话和本轮用量面板添加本地前缀估算。"""
import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

HELPER = r"""
// DSH projects actual billing separately. Estimate only over the loaded conversation.
const localPrefixCache = new WeakMap();
function localPrefixRates(snapshot) {
  const { nodes, turnEnds } = snapshot.legacy;
  const known = localPrefixCache.get(nodes);
  if (known && known.turnEnds === turnEnds) return known;
  const routes = new Map();
  for (const node of snapshot.nodes.values()) {
    if (node.kind !== 'turn-tail') continue;
    const list = node.data.tokenUsage?.routes;
    if (list?.length === 1) routes.set(node.data.turn, list[0]);
  }
  const turns = new Map();
  let previous = null;
  let shared = 0;
  let total = 0;
  for (const node of nodes) {
    if (node.kind === 'compaction') previous = null;
    if (node.kind !== 'assistant' || node.interrupted) continue;
    const usage = node.usage;
    const route = node.providerMetadata ?? node.requestConfig ?? routes.get(node.turn);
    const devEco = /deve?co/i.test(route?.provider ?? '') || /DeepSeek-V4\.1-Flash-1214/i.test(route?.model ?? '');
    if (!devEco || !usage || !(usage.outputTokens > 0)) {
      previous = null;
      continue;
    }
    const input = usage.inputTokens + (usage.cacheReadTokens ?? 0) + (usage.cacheWriteTokens ?? 0);
    if (!Number.isSafeInteger(input) || input <= 0) {
      previous = null;
      continue;
    }
    const prior = previous;
    previous = { input, provider: route.provider, model: route.model, turn: node.turn };
    if (!prior || route.provider !== prior.provider || route.model !== prior.model
        || node.turn < prior.turn || node.turn > prior.turn + 1 || input < prior.input) continue;
    const part = turns.get(node.turn) ?? { shared: 0, total: 0 };
    part.shared += prior.input;
    part.total += input;
    turns.set(node.turn, part);
    shared += prior.input;
    total += input;
  }
  const result = { turnEnds, turns, shared, total };
  localPrefixCache.set(nodes, result);
  return result;
}
function localPrefixLabel(snapshot, turn) {
  const rates = localPrefixRates(snapshot);
  const part = turn === undefined ? rates : rates.turns.get(turn);
  return part?.total ? '~' + formatCacheHitPercent(part.shared, part.total, 1) : null;
}
"""

def patch(source: str) -> str:
    if "function localPrefixRates(snapshot)" in source:
        return source
    changes = [
        ("function cacheHitPercent(usage){", HELPER + "function cacheHitPercent(usage){"),
        ("function UsagePill({useProjection,usePerformanceUsage,t}){",
         "function UsagePill({useChat,useProjection,usePerformanceUsage,t}){"
         "const estimate=useChat(snapshot=>localPrefixLabel(snapshot));"),
        ("const cacheHit=cacheHitPercent(usage);",
         "const cacheHit=usage.cacheReadTokens>0?cacheHitPercent(usage):estimate??cacheHitPercent(usage);"),
        ("TurnUsagePanel,{usage:data.tokenUsage,t}", "TurnUsagePanel,{usage:data.tokenUsage,t,useChat,turn:data.turn}"),
        ("function TurnUsagePanel({usage,t}){",
         "function TurnUsagePanel({usage,t,useChat,turn}){"
         "const estimate=useChat(snapshot=>localPrefixLabel(snapshot,turn));"),
        ("const cacheHit=usage.cacheReadTokens===void 0?null:",
         "const cacheHit=!usage.cacheReadTokens&&estimate?estimate:usage.cacheReadTokens===void 0?null:"),
    ]
    for old, new in changes:
        if source.count(old) != 1:
            raise ValueError("DSH 前端版本不匹配，未修改原文件")
        source = source.replace(old, new)
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, help="dsh-client-ui-chat/lib/client.js")
    args = parser.parse_args()
    path = args.client
    if path is None:
        root = subprocess.check_output(["npm", "root", "-g"], text=True).strip()
        package = Path("@deepseek-ai/dsh-client-ui-chat/lib/client.js")
        nested = Path(root) / "@deepseek-ai/dsh/node_modules" / package
        executable = shutil.which("dsh")
        local = Path(executable).resolve().parents[1] / "node_modules" / package if executable else None
        path = next((p for p in (local, nested, Path(root) / package) if p and p.is_file()), None)
        if not path:
            parser.error("未找到 DSH，请用 --client 指定文件路径")
    source = path.read_text(encoding="utf-8")
    updated = patch(source)
    if source == updated:
        print("DSH 已启用本地估算")
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        candidate = Path(directory) / "client.mjs"
        candidate.write_text(updated, encoding="utf-8")
        subprocess.run(["node", "--check", candidate], check=True)
        shutil.copymode(path, candidate)
        backup = path.with_suffix(".js.before-local-hit")
        if not backup.exists():
            shutil.copy2(path, backup)
        candidate.replace(path)
    print("已启用 DSH 本地估算，原文件备份于", backup)


if __name__ == "__main__":
    main()
