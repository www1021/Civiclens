// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。

/** 解析 SSE（event/data 以空行分隔），逐事件回调。 */
export async function readSse(
  response: Response,
  onEvent: (event: Record<string, unknown>) => void
): Promise<void> {
  const reader = response.body?.getReader();
  if (!reader) return;
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      const dataLine = block.split("\n").find((line) => line.startsWith("data: "));
      if (!dataLine) continue;
      try {
        onEvent(JSON.parse(dataLine.slice(6)) as Record<string, unknown>);
      } catch {
        // 忽略无法解析的片段（如心跳注释）
      }
    }
  }
}

