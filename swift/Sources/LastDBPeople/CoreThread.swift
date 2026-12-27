import Foundation

/// One thread with a 64 MiB stack that runs calls into the LastDB core, in order. The core
/// needs more stack than a Swift task has.
final class CoreThread: @unchecked Sendable {
    private final class Queue: @unchecked Sendable {
        let condition = NSCondition()
        var jobs: [() -> Void] = []
        var ended = false
    }

    private let queue = Queue()

    init(_ name: String) {
        let thread = Thread { [queue] in
            while true {
                queue.condition.lock()
                while queue.jobs.isEmpty, !queue.ended { queue.condition.wait() }
                guard !queue.jobs.isEmpty else { return queue.condition.unlock() }
                let job = queue.jobs.removeFirst()
                queue.condition.unlock()
                autoreleasepool { job() }
            }
        }
        thread.name = name
        thread.stackSize = 64 * 1024 * 1024
        thread.start()
    }

    deinit {
        queue.condition.lock()
        queue.ended = true
        queue.condition.signal()
        queue.condition.unlock()
    }

    func run<T>(_ work: @escaping () throws -> T) async throws -> T {
        try await withCheckedThrowingContinuation { continuation in
            var held: (() throws -> T)? = work
            add {
                let result = Result { try held!() }
                // Let go of what the work holds before the caller hears of it. A LastDB keeps
                // its folder locked until nothing holds it, and the caller may open it again.
                held = nil
                continuation.resume(with: result)
            }
        }
    }

    /// Run this in its turn, with nobody waiting for it.
    func add(_ job: @escaping () -> Void) {
        queue.condition.lock()
        queue.jobs.append(job)
        queue.condition.signal()
        queue.condition.unlock()
    }
}
