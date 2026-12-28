// Compile with the native adapter. This test never asks the OS for settings.
@main
enum NotificationOrdering {
    static func main() {
        var cache = SettingsCache()
        let earlier = cache.begin()
        let later = cache.begin()
        precondition(cache.status == -1)
        cache.finish(later, status: 1)
        cache.finish(earlier, status: 2)
        precondition(cache.status == 1)
        let current = cache.begin()
        cache.finish(current, status: 2)
        cache.finish(later, status: 0)
        precondition(cache.status == 2)
        print("E-04 native: stale permission callbacks ignored (synthetic)")
    }
}
