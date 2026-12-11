/**
 * SSE 流式高频更新合批节流工具（~20 FPS，50ms 窗口），避免逐 token 触发 React 全树重渲染。
 */
export interface ThrottledBuffer<T> {
  push: (updater: (prev: T) => T) => void;
  reset: (initial: T) => void;
  flush: () => void;
  cancel: () => void;
}

export function createThrottledBuffer<T>(
  initial: T,
  onFlush: (value: T) => void,
  intervalMs = 50,
): ThrottledBuffer<T> {
  let current = initial;
  let timer: number | null = null;
  return {
    push(updater) {
      current = updater(current);
      if (timer !== null) return;
      timer = window.setTimeout(() => {
        timer = null;
        onFlush(current);
      }, intervalMs);
    },
    reset(next) {
      if (timer !== null) {
        window.clearTimeout(timer);
        timer = null;
      }
      current = next;
    },
    flush() {
      if (timer !== null) {
        window.clearTimeout(timer);
        timer = null;
      }
      onFlush(current);
    },
    cancel() {
      if (timer !== null) {
        window.clearTimeout(timer);
        timer = null;
      }
    },
  };
}
