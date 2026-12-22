let saveQueue: Promise<unknown> = Promise.resolve()

export function enqueueSave<T>(fn: () => Promise<T>): Promise<T> {
  const run = saveQueue.then(fn, fn)
  saveQueue = run.catch(() => undefined)
  return run
}
