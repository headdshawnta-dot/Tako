// Following the owner by itself: a minute on the same ordinary window and the body goes there without being asked.
// Pure: no window, no clock of its own (`look` is handed the time and what the app saw this moment), so the test holds it.
struct AutoFollow {
    /// Seconds on the same window before it goes over.
    static let dwell: Double = 60
    /// Longer than this between two looks (a sleep, a stall) is not time on the window.
    static let longestStep: Double = 4
    /// Peeling it off by the owner's own hand stops the following; a window closing or throwing it off does not.
    static let pauseReasons: Set<String> = ["menu", "dragged away"]

    /// The window being timed.
    private(set) var candidate: Int?
    /// Seconds counted on it: only while Tako may go over and is not already there.
    private(set) var counted: Double = 0
    /// Taken off by the owner: no following until they stick it themselves (for this run only; a restart begins again).
    private(set) var paused = false
    private var last: Double?

    /// A peel-off, with the reason the body logged.
    mutating func peeled(_ reason: String) {
        guard Self.pauseReasons.contains(reason) else { return }
        paused = true
        candidate = nil
        counted = 0
    }

    /// Stuck somewhere by the owner's own doing (the Dock line, back onto it, dragged back, the shortcut, `stickTo`).
    mutating func ownerStuck() { paused = false }

    /// One look. `window`: the ordinary window the front app shows (nil when it has none); `frontIsTako`: Tako itself is in
    /// front, which is not a change of window; `attached`: the window it is stuck to now. Returns the window to go to when
    /// the dwell is up, once and always resuming after.
    mutating func look(now: Double, window: Int?, frontIsTako: Bool, attached: Int?,
                       muted: Bool = false, hidden: Bool = false, grabbed: Bool = false, away: Bool = false,
                       blocked: Bool = false) -> Int? {
        let gap = last.map { now - $0 } ?? 0
        last = now
        guard !paused else { candidate = nil; counted = 0; return nil }
        if let window {
            if window != candidate { candidate = window; counted = 0 }
        } else if !frontIsTako {
            candidate = nil; counted = 0
            return nil
        }
        guard let current = candidate else { return nil }
        if attached == current { counted = 0; return nil }   // already there: nothing, and a new minute after any peel
        if muted || hidden || grabbed || away || blocked { return nil }
        guard gap <= Self.longestStep else { counted = 0; return nil }   // a stall or a sleep in between: count again
        counted += max(0, gap)
        guard counted >= Self.dwell else { return nil }
        counted = 0
        return current
    }
}
