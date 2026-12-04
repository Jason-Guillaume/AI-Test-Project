/**
 * 业务场景 DAG 拓扑校验工具：支持任意节点顺序的 Kahn 拓扑排序与环路检测。
 */

export function validateDagSteps(steps: Array<Record<string, unknown>>): string | null {
  if (!steps.length) return '至少需要编排一个步骤节点';
  const idSet = new Set(steps.map((s) => String(s.id ?? '')));
  const inDegree = new Map<string, number>();
  const adj = new Map<string, string[]>();
  for (const s of steps) {
    const id = String(s.id ?? '');
    if ((s.type ?? 'api') === 'api' && !s.api_definition_id) {
      return `节点「${String(s.name ?? id)}」未绑定项目接口`;
    }
    if (s.type === 'assert' && !s.assertion && !s.rule) {
      return `断言节点「${String(s.name ?? id)}」未配置断言规则`;
    }
    inDegree.set(id, 0);
    adj.set(id, []);
  }
  for (const s of steps) {
    const id = String(s.id ?? '');
    const deps = Array.isArray(s.depends_on) ? s.depends_on : s.depends_on ? [s.depends_on] : [];
    for (const dep of deps) {
      const depId = String(dep);
      if (!idSet.has(depId)) return `节点「${String(s.name ?? id)}」引用了不存在的前置步骤`;
      adj.get(depId)!.push(id);
      inDegree.set(id, (inDegree.get(id) ?? 0) + 1);
    }
  }
  const queue = [...inDegree.entries()].filter(([, d]) => d === 0).map(([k]) => k);
  let visited = 0;
  while (queue.length > 0) {
    const u = queue.shift()!;
    visited += 1;
    for (const v of adj.get(u) ?? []) {
      const next = (inDegree.get(v) ?? 0) - 1;
      inDegree.set(v, next);
      if (next === 0) queue.push(v);
    }
  }
  return visited === steps.length ? null : '流程图存在循环依赖，请移除环形连线';
}
