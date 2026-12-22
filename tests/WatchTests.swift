import Foundation

@main
struct WatchTests {
    static func main() throws {
        let first = Port(id: 1, active: true, lanes: 4, model: "PG27UCDM")
        let second = Port(id: 2, active: true, lanes: 4, model: "PG27UCDM")
        let waiting = Port(id: 2, active: false, lanes: 0, model: nil)
        let match = Sample(hubs: [10, 20], ports: [waiting, first], blocked: true)
        let good = Sample(hubs: [10, 20], ports: [first, second])
        let alone = Sample(hubs: [10], ports: [first])
        let other = Port(id: 1, active: true, lanes: 4, model: "Other")
        precondition(match.candidate != nil)
        precondition(good.candidate == nil && alone.candidate == nil)
        precondition(Sample(hubs: [10], ports: [first, waiting]).candidate == nil)
        precondition(Sample(hubs: [10, 20], ports: [other, waiting]).candidate == nil)
        precondition(Sample(hubs: [10, 20], ports: [first]).candidate == nil)
        precondition(Port(id: 1, properties: ["ParentPortTypeDescription": "HDMI",
                                                "HPD_StateDescription": "High"]) == nil)
        precondition(Port(id: 1, properties: ["ParentPortTypeDescription": "USB-C",
                                                "HPD_StateDescription": "Low"]) == nil)
        let empty = Sample(hubs: [], ports: [])
        var policy = Policy()
        precondition(policy.check(empty, at: 0) == .idle)
        precondition(policy.check(alone, at: 1) == .idle)
        precondition(policy.check(good, at: 2) == .after(60))
        precondition(policy.check(match, at: 5) == .after(2))
        precondition(policy.check(match, at: 6) == .after(1))
        precondition(policy.check(good, at: 7) == .after(60))
        precondition(policy.check(match, at: 8) == .after(2))
        precondition(policy.check(match, at: 10) == .repair)
        // No worker started, e.g. a spawn error. A later check must still be allowed.
        precondition(policy.check(match, at: 11) == .repair)
        policy.repairStarted()
        precondition(policy.check(match, at: 70) == .after(60))
        precondition(policy.check(alone, at: 72) == .idle)
        precondition(policy.check(match, at: 73) == .after(60))
        let replug = Sample(hubs: [10, 30], ports: [first, waiting], blocked: true)
        precondition(policy.check(replug, at: 75) == .after(2))
        precondition(policy.check(replug, at: 77) == .repair)
        var settling = Policy()
        settling.event(at: 10)
        let delayed = Sample(hubs: [10, 20], ports: [first])
        precondition(settling.check(delayed, at: 11) == .after(2))
        precondition(settling.check(delayed, at: 30) == .after(60))
        precondition(settling.check(match, at: 90) == .after(2))
        precondition(settling.check(match, at: 92) == .repair)
        let mapping: [[String: Any]] = [["ProductName": "PG27UCDM", "PipeIDs": [0, 1]],
                                         ["ProductName": ""]]
        precondition(!isBlocked(mapping, pending: []))
        precondition(isBlocked(mapping, pending: ["atc1,0"]))
        precondition(!isBlocked([["ProductName": "PG27UCDM", "PipeIDs": [0]]], pending: ["atc1,0"]))
        var pending = Policy()
        pending.event(at: 0)
        let unfinished = Sample(hubs: [10, 20], ports: [first, waiting])
        precondition(pending.check(unfinished, at: 1) == .after(2))
        precondition(pending.check(unfinished, at: 3) == .after(2))
        precondition(pending.check(match, at: 5) == .repair)
        if CommandLine.arguments.count == 3 {
            // Run the real timer + Process callback against a fixture, never the display helper.
            let observer = try Observer(python: CommandLine.arguments[1], script: CommandLine.arguments[2],
                                        readSample: { match })
            try observer.start()
            withExtendedLifetime(observer) { RunLoop.main.run(until: Date().addingTimeInterval(6)) }
            exit(99)
        }
        print("Watcher policy passed")
    }
}
