// Native hot-plug observer. Only the existing Python helper changes EDID.
import AppKit
import IOKit

struct Port {
    let id: UInt64
    let active: Bool
    let lanes: Int
    let model: String?
}

extension Port {
    init?(id: UInt64, properties: [String: Any]) {
        guard properties["ParentPortTypeDescription"] as? String == "USB-C",
              properties["HPD_StateDescription"] as? String == "High" else { return nil }
        self.init(id: id, active: properties["Active"] as? Bool == true,
                  lanes: properties["LaneCount"] as? Int ?? 0, model: properties["ProductName"] as? String)
    }
}

struct Sample {
    let hubs: [UInt64]
    let ports: [Port]
    var blocked = false

    var candidate: [UInt64]? {
        guard hubs.count == 2, ports.count == 2,
              ports[0].active != ports[1].active,
              let active = ports.first(where: { $0.active }),
              active.lanes > 0, active.model == "PG27UCDM" else { return nil }
        return hubs.sorted() + ports.map(\.id).sorted()
    }
}

enum Action: Equatable {
    case idle, after(TimeInterval), repair
}

struct Policy {
    private var settlingUntil: TimeInterval = 0
    private var candidate: [UInt64]?
    private var since: TimeInterval = 0
    private var tried: [UInt64]?

    mutating func event(at now: TimeInterval) {
        settlingUntil = now + 12
    }

    mutating func check(_ sample: Sample, at now: TimeInterval) -> Action {
        let key = sample.candidate
        if candidate != key {
            candidate = key
            since = now
        }
        guard sample.hubs.count == 2 else { return .idle }
        if let key, tried != key {
            let remaining = 2 - (now - since)
            if remaining > 0 { return .after(remaining) }
            if sample.blocked { return .repair }
            return .after(now < settlingUntil ? 2 : 60)
        }
        // A hub may enumerate before its DisplayPort link. Only retry while settling.
        if key == nil && sample.ports.filter(\.active).count < 2 && now < settlingUntil {
            return .after(2)
        }
        return .after(60)
    }

    mutating func repairStarted() {
        tried = candidate
    }
}

private let transport = "IOPortTransportStateDisplayPort"
private let usb = "IOUSBHostDevice"

private func matching(_ name: String) -> CFDictionary {
    let dictionary = IOServiceMatching(name)! as NSMutableDictionary
    if name == usb {
        dictionary["idVendor"] = 0x0b05
        dictionary["idProduct"] = 0x1bfd
    }
    return dictionary
}

private func drain(_ iterator: io_iterator_t, _ body: (io_service_t, UInt64) -> Void) {
    while true {
        let service = IOIteratorNext(iterator)
        guard service != 0 else { break }
        defer { IOObjectRelease(service) }
        var id: UInt64 = 0
        if IORegistryEntryGetRegistryEntryID(service, &id) == KERN_SUCCESS { body(service, id) }
    }
}

private func enumerate(_ name: String, _ body: (io_service_t, UInt64) -> Void) throws {
    var iterator: io_iterator_t = 0
    let code = IOServiceGetMatchingServices(kIOMainPortDefault, matching(name), &iterator)
    guard code == KERN_SUCCESS else { throw NSError(domain: name, code: Int(code)) }
    defer { IOObjectRelease(iterator) }
    drain(iterator, body)
}

private func sample() throws -> Sample {
    var hubs: [UInt64] = []
    try enumerate(usb) { _, id in hubs.append(id) }
    var ports: [Port] = []
    if hubs.count == 2 {
        try enumerate(transport) { service, id in
            var properties: Unmanaged<CFMutableDictionary>?
            guard IORegistryEntryCreateCFProperties(service, &properties, nil, 0) == KERN_SUCCESS,
                  let info = properties?.takeRetainedValue() as? [String: Any],
                  let port = Port(id: id, properties: info) else { return }
            ports.append(port)
        }
    }
    var result = Sample(hubs: hubs, ports: ports)
    if result.candidate != nil {
        let mapping: [[String: Any]] = property("AppleDisplayConnectionManager", "ConnectionMapping") ?? []
        let pending: [String] = property("AppleT603XDisplayCrossbar", "pending-dfps") ?? []
        result.blocked = isBlocked(mapping, pending: pending)
    }
    return result
}

private func property<T>(_ service: String, _ key: String) -> T? {
    let entry = IOServiceGetMatchingService(kIOMainPortDefault, matching(service))
    guard entry != 0 else { return nil }
    defer { IOObjectRelease(entry) }
    return IORegistryEntryCreateCFProperty(entry, key as CFString, nil, 0)?.takeRetainedValue() as? T
}

func isBlocked(_ mapping: [[String: Any]], pending: [String]) -> Bool {
    let screens = mapping.filter { $0["ProductName"] as? String == "PG27UCDM" }
    return pending.count == 1 && screens.count == 1
        && (screens[0]["PipeIDs"] as? [Int])?.sorted() == [0, 1]
}

private func log(_ text: String) {
    FileHandle.standardError.write(Data("\(Date()) \(text)\n".utf8))
}

final class Observer {
    private let notifications: IONotificationPortRef
    private enum Notice { case usbChange, portAdded, portRemoved }
    private var notices: [io_iterator_t: Notice] = [:]
    private var interests: [UInt64: io_object_t] = [:]
    private var wake: NSObjectProtocol?
    private var signals: [DispatchSourceSignal] = []
    private var policy = Policy()
    private var timer: DispatchSourceTimer?
    private var eventQueued = false
    private var lastStatus = ""
    private var worker: Process?
    private var stopping = false
    private let python: String
    private let script: String
    private let readSample: () throws -> Sample

    init(python: String, script: String, readSample: @escaping () throws -> Sample = sample) throws {
        guard let port = IONotificationPortCreate(kIOMainPortDefault) else {
            throw NSError(domain: "IONotificationPortCreate", code: 1)
        }
        notifications = port
        self.python = python
        self.script = script
        self.readSample = readSample
    }

    func start() throws {
        let context = Unmanaged.passUnretained(self).toOpaque()
        IONotificationPortSetDispatchQueue(notifications, .main)
        for name in [usb, transport] {
            for kind in [kIOFirstMatchNotification, kIOTerminatedNotification] {
                var iterator: io_iterator_t = 0
                let code = IOServiceAddMatchingNotification(notifications, kind, matching(name), {
                    context, iterator in
                    let owner = Unmanaged<Observer>.fromOpaque(context!).takeUnretainedValue()
                    owner.consume(iterator)
                    owner.event()
                }, context, &iterator)
                guard code == KERN_SUCCESS else { throw NSError(domain: kind, code: Int(code)) }
                notices[iterator] = name == usb ? .usbChange :
                    (kind == kIOFirstMatchNotification ? .portAdded : .portRemoved)
                // Initial drain both finds already connected hardware and arms the callback.
                consume(iterator)
            }
        }
        wake = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didWakeNotification, object: nil, queue: .main
        ) { [weak self] _ in self?.event() }
        for number in [SIGINT, SIGTERM, SIGHUP] {
            signal(number, SIG_IGN)
            let source = DispatchSource.makeSignalSource(signal: number, queue: .main)
            source.setEventHandler { [weak self] in self?.stop() }
            source.resume()
            signals.append(source)
        }
        log("PG27UCDM: watching IOKit and wake notifications")
        event()
    }

    private func consume(_ iterator: io_iterator_t) {
        drain(iterator) { service, id in
            if notices[iterator] == .portRemoved {
                if let token = interests.removeValue(forKey: id) { IOObjectRelease(token) }
            } else if notices[iterator] == .portAdded && interests[id] == nil {
                // Some hot-plug changes arrive on an existing transport object.
                var token: io_object_t = 0
                let code = IOServiceAddInterestNotification(notifications, service, kIOGeneralInterest,
                    { context, _, message, _ in
                        // kIOMessageServicePropertyChange (IOMessage.h macro unavailable in Swift).
                        if message == 0xe0000130 {
                            Unmanaged<Observer>.fromOpaque(context!).takeUnretainedValue().event()
                        }
                    }, Unmanaged.passUnretained(self).toOpaque(), &token)
                if code == KERN_SUCCESS { interests[id] = token }
            }
        }
    }

    private func event() {
        guard !stopping, !eventQueued, worker == nil else { return }
        eventQueued = true
        policy.event(at: ProcessInfo.processInfo.systemUptime)
        schedule(0.35)
    }

    private func schedule(_ delay: TimeInterval) {
        timer?.cancel()
        let next = DispatchSource.makeTimerSource(queue: .main)
        next.schedule(deadline: .now() + delay, leeway: delay >= 60 ? .seconds(5) : .milliseconds(100))
        next.setEventHandler { [weak self] in self?.evaluate() }
        next.resume()
        timer = next
    }

    private func evaluate() {
        timer?.cancel()
        timer = nil
        eventQueued = false
        guard !stopping, worker == nil else { return }
        do {
            let reading = try readSample()
            let active = reading.ports.filter { $0.active && $0.lanes > 0 }.count
            let summary = reading.hubs.count == 2
                ? "ASUS USB: 2, USB-C signals: \(reading.ports.count), active: \(active)"
                : "ASUS USB: \(reading.hubs.count), waiting for two devices"
            if summary != lastStatus {
                log(summary)
                lastStatus = summary
            }
            let action = policy.check(reading, at: ProcessInfo.processInfo.systemUptime)
            switch action {
            case .idle: break
            case .after(let delay): schedule(delay)
            case .repair: try repair()
            }
        } catch {
            log("Watcher error: \(error)")
            schedule(60)
        }
    }

    private func repair() throws {
        let task = Process()
        task.executableURL = URL(fileURLWithPath: python)
        task.arguments = ["-I", "-u", script, "fix"]
        task.terminationHandler = { [weak self] child in
            DispatchQueue.main.async {
                guard let self else { return }
                self.worker = nil
                log("Recovery finished (\(child.terminationStatus))")
                if child.terminationStatus == 2 || child.terminationReason == .uncaughtSignal {
                    exit(2)
                }
                if self.stopping { exit(0) }
                self.event()
            }
        }
        log("Two USB-C signals, one active display. Checking allocation.")
        try task.run()
        worker = task
        policy.repairStarted()
    }

    private func stop() {
        guard !stopping else { return }
        stopping = true
        // Let the bounded repair verify its result or finish its rollback before exiting.
        if worker == nil { exit(0) }
    }
}

#if !WATCH_TESTS
@main
struct PG27Watch {
    static func main() throws {
        let args = CommandLine.arguments
        guard args.count == 3 else {
            log("Usage: pg27watch /path/to/python3 /path/to/pg27ucdm.py")
            exit(1)
        }
        let dir = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Caches/io.github.imvitalya.asus-pg27ucdm-mac")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let lock = open(dir.appendingPathComponent("watch.lock").path, O_RDWR | O_CREAT | O_CLOEXEC, 0o600)
        guard lock >= 0, flock(lock, LOCK_EX | LOCK_NB) == 0 else {
            log("Cannot acquire watch.lock. Is the watcher already running?")
            exit(1)
        }
        let observer = try Observer(python: args[1], script: args[2])
        try observer.start()
        withExtendedLifetime(observer) { RunLoop.main.run() }
    }
}
#endif
