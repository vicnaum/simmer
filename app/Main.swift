import AppKit

@main
struct Main {
    @MainActor static func main() {
        let app = NSApplication.shared
        // "Simmer Trial" is this same app with another address in its Info.plist (see package.py --trial).
        let info = Bundle.main.infoDictionary ?? [:]
        let home = (info["SessHomeURL"] as? String).flatMap(URL.init(string:))
        let delegate = home.map { SimmerApp(homeURL: $0) } ?? SimmerApp()
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        app.dockTile.badgeLabel = info["SessDockBadge"] as? String
        withExtendedLifetime(delegate) { app.run() }
    }
}
