import Darwin
import MachO

func fail(_ operation: String, _ error: Int32, status: Int32 = 1) -> Never {
    fputs("simmer-agent: \(operation): \(String(cString: strerror(error)))\n", stderr)
    exit(status)
}

func launch(_ arguments: [String], childMask: sigset_t, defaults: sigset_t) -> pid_t {
    var child: pid_t = 0
    var attributes: posix_spawnattr_t?
    let setup = posix_spawnattr_init(&attributes)
    guard setup == 0 else { fail("posix_spawnattr_init", setup) }
    defer { posix_spawnattr_destroy(&attributes) }

    var mask = childMask
    var signals = defaults
    posix_spawnattr_setsigmask(&attributes, &mask)
    posix_spawnattr_setsigdefault(&attributes, &signals)
    posix_spawnattr_setflags(&attributes, Int16(POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF))

    var argv = arguments.map { strdup($0) }
    defer { argv.forEach { free($0) } }
    guard argv.allSatisfy({ $0 != nil }) else { fail("strdup", ENOMEM) }
    argv.append(nil)
    let program = arguments[0]
    let result = posix_spawn(&child, program, nil, &attributes, &argv, environ)
    guard result == 0 else { fail(program, result, status: result == ENOENT ? 127 : 126) }
    return child
}

/// The service inside Simmer.app, next to this program: launchd can't put bundle paths in ProgramArguments.
func bundledService() -> [String] {
    var size: UInt32 = 0
    _NSGetExecutablePath(nil, &size)
    var buffer = [CChar](repeating: 0, count: Int(size))
    guard _NSGetExecutablePath(&buffer, &size) == 0, let real = realpath(buffer, nil) else { return [] }
    defer { free(real) }
    let parts = String(cString: real).split(separator: "/")
    guard parts.count > 2 else { return [] }
    let resources = "/" + parts.dropLast(2).joined(separator: "/") + "/Resources"
    return [resources + "/python/bin/python3", "-B", resources + "/sess/service.py"]
}

let given = Array(CommandLine.arguments.dropFirst())
let arguments = given.isEmpty ? bundledService() : given
guard let program = arguments.first, program.hasPrefix("/") else {
    fputs("Usage: simmer-agent /absolute/path/to/program [args ...]\n", stderr)
    exit(64)
}

// Block before spawn so a signal received during startup can be forwarded once
// the child exists. Consume signals on the same thread that reaps the child.
let watched = [SIGTERM, SIGINT, SIGHUP, SIGCHLD]
var signals = sigset_t()
sigemptyset(&signals)
for number in watched { sigaddset(&signals, number) }
var childMask = sigset_t()
let blocked = pthread_sigmask(SIG_BLOCK, &signals, &childMask)
guard blocked == 0 else { fail("pthread_sigmask", blocked) }
for number in watched {
    signal(number, SIG_DFL)
    sigdelset(&childMask, number)
}
// Darwin discards a default-disposition SIGCHLD even while it is blocked.
// Install a handler so sigwait can consume it. The child gets SIG_DFL.
signal(SIGCHLD, { _ in })

let child = launch(arguments, childMask: childMask, defaults: signals)
while true {
    var status: Int32 = 0
    let waited = waitpid(child, &status, WNOHANG)
    if waited == child {
        // Darwin's wait status stores the terminating signal in the low 7 bits
        // and the normal exit status in the next byte.
        let terminatingSignal = status & 0x7f
        if terminatingSignal == 0 { exit((status >> 8) & 0xff) }
        signal(terminatingSignal, SIG_DFL)
        var unblocked = sigset_t()
        sigemptyset(&unblocked)
        sigaddset(&unblocked, terminatingSignal)
        pthread_sigmask(SIG_UNBLOCK, &unblocked, nil)
        raise(terminatingSignal)
        exit(128 + terminatingSignal)
    }
    if waited == -1 {
        if errno == EINTR { continue }
        fail("waitpid", errno)
    }
    var received: Int32 = 0
    let result = sigwait(&signals, &received)
    guard result == 0 else { fail("sigwait", result) }
    if received != SIGCHLD { kill(child, received) }
}
