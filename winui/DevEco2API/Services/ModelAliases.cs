namespace DevEco2API.Services;

public sealed record AliasDraft(Dictionary<string, string> Original, Dictionary<string, string> Edited)
{
    public bool Changed => !ModelAliases.Equal(Original, Edited);

    // Only change keys touched in the editor. Reconcile against the latest locked file.
    public Dictionary<string, string> Merge(Dictionary<string, string> latest)
    {
        var result = new Dictionary<string, string>(latest);
        foreach (var name in Original.Keys.Union(Edited.Keys))
        {
            var before = Original.GetValueOrDefault(name);
            var after = Edited.GetValueOrDefault(name);
            if (before == after) continue;
            var current = latest.GetValueOrDefault(name);
            if (current != before && current != after)
                throw new InvalidOperationException($"别名 {name} 已被其他进程修改。请重新加载别名后重试。");
            if (after == null) result.Remove(name);
            else result[name] = after;
        }
        return ModelAliases.Validate(result.Select(pair => (pair.Key, pair.Value)));
    }
}

internal static class ModelAliases
{
    public static bool Equal(Dictionary<string, string> left, Dictionary<string, string> right)
        => left.Count == right.Count && left.All(pair => right.GetValueOrDefault(pair.Key) == pair.Value);

    public static Dictionary<string, string> Validate(IEnumerable<(string Name, string Target)> rows)
    {
        var aliases = new Dictionary<string, string>(StringComparer.Ordinal);
        foreach (var row in rows)
        {
            var name = row.Name.Trim();
            var target = row.Target.Trim();
            if (name.Length == 0 || target.Length == 0)
                throw new ArgumentException("请填写别名和目标模型，或删除空行。");
            if (!aliases.TryAdd(name, target))
                throw new ArgumentException($"别名 {name} 重复。");
        }
        foreach (var start in aliases.Keys)
        {
            var path = new HashSet<string>();
            var current = start;
            while (aliases.TryGetValue(current, out var next))
            {
                if (!path.Add(current)) throw new ArgumentException($"别名 {current} 存在循环引用。");
                current = next;
            }
        }
        return aliases;
    }

    public static string Resolve(string input, Dictionary<string, string> aliases, string model, bool autoMap)
    {
        var name = input.Trim();
        if (aliases.TryGetValue(name, out var direct)) return direct;
        if (name.Length == 0 || (autoMap && name.StartsWith("claude-", StringComparison.OrdinalIgnoreCase)))
            return ConfigDefaults.MigrateModel(model.Trim());
        return name;
    }
}
