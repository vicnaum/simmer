import AppKit
import ServiceManagement
#if canImport(Sparkle)      // not in the window for a checkout (window.py), which never updates itself
import Sparkle
#endif
import WebKit

/// The name from Info.plist, so a second build ("Simmer Trial") names its window and menus correctly.
let appName = Bundle.main.infoDictionary?["CFBundleName"] as? String ?? "Simmer"

final class SimmerWebView: WKWebView {
    let homeURL: URL

    init(homeURL: URL) {
        self.homeURL = homeURL
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()
        super.init(frame: .zero, configuration: configuration)
        registerForDraggedTypes(Array(Set(registeredDraggedTypes + [.fileURL])))
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("Use init(homeURL:)") }

    func isSessionURL(_ url: URL?) -> Bool {
        url?.scheme == homeURL.scheme && url?.host == homeURL.host && url?.port == homeURL.port
    }

    private func isFileDrag(_ sender: NSDraggingInfo) -> Bool {
        sender.draggingPasteboard.types?.contains(.fileURL) == true
    }

    private func fileDragOperation(_ sender: NSDraggingInfo) -> NSDragOperation {
        isSessionURL(url) && sender.draggingSourceOperationMask.contains(.copy) ? .copy : []
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        isFileDrag(sender) ? fileDragOperation(sender) : super.draggingEntered(sender)
    }

    override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
        isFileDrag(sender) ? fileDragOperation(sender) : super.draggingUpdated(sender)
    }

    override func draggingExited(_ sender: NSDraggingInfo?) {
        if let sender, isFileDrag(sender) { return }
        super.draggingExited(sender)
    }

    override func prepareForDragOperation(_ sender: NSDraggingInfo) -> Bool {
        isFileDrag(sender) ? fileDragOperation(sender) == .copy : super.prepareForDragOperation(sender)
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard isFileDrag(sender) else { return super.performDragOperation(sender) }
        guard fileDragOperation(sender) == .copy else { return false }
        let files = sender.draggingPasteboard.readObjects(
            forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]
        ) as? [URL] ?? []
        let paths = files.map(\.path)
        guard !paths.isEmpty, let json = try? JSONEncoder().encode(paths) else { return false }

        // Encode filenames as data, including quotes, line breaks, and backslashes.
        let arguments = String(decoding: json, as: UTF8.self)
        evaluateJavaScript("""
            typeof window.sessInsertPaths === "function"
              ? window.sessInsertPaths(\(arguments))
              : null
            """) { [weak self] value, error in
            if value as? Bool == true { return }
            guard let window = self?.window, window.isVisible, window.attachedSheet == nil else { return }
            let alert = NSAlert()
            alert.messageText = "Couldn’t insert the dropped paths"
            alert.informativeText = value as? Bool == false
                ? "Open a session with an editable message box and drop the items again."
                : "Reload Simmer and try again. Path drops require an updated Simmer web page."
            if let error { NSLog("Simmer path drop failed: %@", error.localizedDescription) }
            alert.beginSheetModal(for: window)
        }
        return true
    }

    override func concludeDragOperation(_ sender: NSDraggingInfo?) {
        if let sender, isFileDrag(sender) { return }
        super.concludeDragOperation(sender)
    }
}

@MainActor
final class SimmerApp: NSObject, NSApplicationDelegate, NSWindowDelegate, NSMenuItemValidation, WKNavigationDelegate {
    private let webView: SimmerWebView
    private var window: NSWindow!
    private var lastSessionURL: URL
    private var showingOffline = false
    private var retry: DispatchWorkItem?
    private var failures = 0
    /// Asks GitHub once a day for a newer version (SUFeedURL). A build without that address never asks.
    #if canImport(Sparkle)
    private let updater = Bundle.main.infoDictionary?["SUFeedURL"] == nil ? nil
        : SPUStandardUpdaterController(startingUpdater: false, updaterDelegate: nil, userDriverDelegate: nil)
    #endif

    init(homeURL: URL = URL(string: "http://127.0.0.1:8787/")!) {
        webView = SimmerWebView(homeURL: homeURL)
        lastSessionURL = homeURL
        super.init()
        webView.navigationDelegate = self
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        installMenus()
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1200, height: 780),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered, defer: false
        )
        window.title = appName
        window.minSize = NSSize(width: 420, height: 300)
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.contentView = webView
        window.center()
        _ = window.setFrameUsingName("Simmer Main Window")
        window.setFrameAutosaveName("Simmer Main Window")
        self.window = window
        window.makeKeyAndOrderFront(nil)
        startService()
        watchService()
        loadSession()
        #if canImport(Sparkle)
        updater?.startUpdater()
        #endif
        // TODO: Show notifications and a Dock badge when sessions need attention.
    }

    /// Register the background service inside this app. It starts now and at every login.
    private func startService(again: Bool = false) {
        guard let name = Bundle.main.infoDictionary?["SessService"] as? String else { return }
        // A checkout already runs as this user's own LaunchAgent on the same address.
        let agents = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/LaunchAgents")
        let checkout = ["com.simmer.checkout.web.plist", "com.sess.web.plist"]
            .contains { FileManager.default.fileExists(atPath: agents.appendingPathComponent($0).path) }
        let trial = Bundle.main.infoDictionary?["SessTrial"] as? Bool == true
        if !trial && checkout { return }
        let service = SMAppService.agent(plistName: name + ".plist")
        // After an update the service still runs the previous version until it is registered again.
        let build = Bundle.main.infoDictionary?["SessCommit"] as? String ?? ""
        let known = UserDefaults.standard.string(forKey: "serviceBuild")
        if service.status == .enabled {
            if known == build && !again { return }
            service.unregister { error in
                if let error { NSLog("Simmer service could not be stopped: %@", error.localizedDescription) }
                DispatchQueue.main.async { self.register(service, build: build) }
            }
        } else {
            register(service, build: build)
        }
    }

    /// Start the service again when it is registered but not running, for example after it was stopped by hand.
    private func watchService() {
        guard Bundle.main.infoDictionary?["SessService"] != nil else { return }
        Timer.scheduledTimer(withTimeInterval: 10, repeats: true) { [weak self] _ in
            guard let self else { return }
            MainActor.assumeIsolated {
                let request = URLRequest(url: self.webView.homeURL.appendingPathComponent("api/state"), timeoutInterval: 8)
                URLSession.shared.dataTask(with: request) { _, _, error in
                    // Only a refused connection: a busy server answers late, but it is there.
                    let gone = (error as? URLError)?.code == .cannotConnectToHost
                    DispatchQueue.main.async {
                        self.failures = gone ? self.failures + 1 : 0
                        // Again every few minutes if that didn't help.
                        if self.failures % 18 == 2 { self.startService(again: true) }
                    }
                }.resume()
            }
        }
    }

    private func register(_ service: SMAppService, build: String, attempt: Int = 1) {
        do {
            try service.register()
            UserDefaults.standard.set(build, forKey: "serviceBuild")
        } catch {
            NSLog("Simmer service registration failed: %@", error.localizedDescription)
            // launchd can still be ending the previous version.
            if service.status != .requiresApproval && attempt < 5 {
                DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
                    self.register(service, build: build, attempt: attempt + 1)
                }
                return
            }
        }
        if service.status == .requiresApproval {
            let alert = NSAlert()
            alert.messageText = "Allow Simmer to run in the background"
            alert.informativeText = "Simmer keeps your sessions running after you close its window. "
                + "Turn it on under Allow in the Background."
            alert.addButton(withTitle: "Open System Settings")
            alert.addButton(withTitle: "Later")
            alert.beginSheetModal(for: window) { response in
                if response == .alertFirstButtonReturn { SMAppService.openSystemSettingsLoginItems() }
            }
        }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        return true
    }

    @objc private func reload() {
        if !showingOffline && webView.isSessionURL(webView.url) {
            webView.reloadFromOrigin()
        } else {
            loadSession()
        }
    }

    private func loadSession() {
        retry?.cancel()
        retry = nil
        if let url = webView.url, webView.isSessionURL(url) { lastSessionURL = url }
        webView.load(URLRequest(url: lastSessionURL, cachePolicy: .reloadIgnoringLocalCacheData,
                                timeoutInterval: 8))
    }

    private func showOfflinePage() {
        if !showingOffline {
            showingOffline = true
            webView.loadHTMLString(Bundle.main.infoDictionary?["SessService"] == nil ? Self.checkoutOfflinePage : Self.offlinePage, baseURL: nil)
        }
        retry?.cancel()
        let attempt = DispatchWorkItem { [weak self] in self?.loadSession() }
        retry = attempt
        DispatchQueue.main.asyncAfter(deadline: .now() + 4, execute: attempt)
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else {
            decisionHandler(.cancel)
            return
        }
        if self.webView.isSessionURL(url) {
            if action.targetFrame == nil {
                decisionHandler(.cancel)
                webView.load(action.request)
            } else {
                decisionHandler(.allow)
            }
        } else if url.absoluteString == "about:blank" && showingOffline {
            decisionHandler(.allow)
        } else {
            decisionHandler(.cancel)
            guard action.targetFrame?.isMainFrame != false else { return }
            if url.scheme == "simmer-retry" && showingOffline {
                loadSession()
            } else if url.scheme == "https" || url.scheme == "http" {
                NSWorkspace.shared.open(url)
            }
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if response.isForMainFrame, let response = response.response as? HTTPURLResponse,
           self.webView.isSessionURL(response.url), response.statusCode >= 400 {
            decisionHandler(.cancel)
            showOfflinePage()
        } else {
            decisionHandler(.allow)
        }
    }

    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        if let url = webView.url, self.webView.isSessionURL(url) {
            lastSessionURL = url
            showingOffline = false
            retry?.cancel()
            retry = nil
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
                 withError error: Error) {
        navigationFailed(error)
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        navigationFailed(error)
    }

    private func navigationFailed(_ error: Error) {
        let error = error as NSError
        if error.domain == NSURLErrorDomain && error.code == NSURLErrorCancelled { return }
        if error.domain == "WebKitErrorDomain" && error.code == 102 { return }  // policy cancellation
        showOfflinePage()
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        showingOffline = false
        loadSession()
    }

    #if canImport(Sparkle)
    @objc private func toggleDailyCheck(_ sender: NSMenuItem) {
        updater?.updater.automaticallyChecksForUpdates.toggle()
    }
    #endif

    func validateMenuItem(_ item: NSMenuItem) -> Bool {
        #if canImport(Sparkle)
        if item.action == #selector(toggleDailyCheck(_:)) {
            item.state = updater?.updater.automaticallyChecksForUpdates == true ? .on : .off
        }
        #endif
        return true
    }

    private func installMenus() {
        let main = NSMenu()
        func addMenu(_ title: String, _ items: [NSMenuItem]) -> NSMenu {
            let item = NSMenuItem()
            let menu = NSMenu(title: title)
            items.forEach(menu.addItem)
            item.submenu = menu
            main.addItem(item)
            return menu
        }
        func item(_ title: String, _ action: String, _ key: String = "",
                  modifiers: NSEvent.ModifierFlags = .command) -> NSMenuItem {
            let item = NSMenuItem(title: title, action: NSSelectorFromString(action), keyEquivalent: key)
            item.keyEquivalentModifierMask = modifiers
            return item
        }

        var updates: [NSMenuItem] = []
        #if canImport(Sparkle)
        if let updater {
            let check = NSMenuItem(title: "Check for Updates…",
                                   action: #selector(SPUStandardUpdaterController.checkForUpdates(_:)), keyEquivalent: "")
            check.target = updater
            let daily = NSMenuItem(title: "Check for Updates Automatically", action: nil, keyEquivalent: "")
            daily.target = self
            daily.action = #selector(toggleDailyCheck(_:))
            updates = [check, daily]
        }
        #endif
        _ = addMenu(appName, [item("About \(appName)", "orderFrontStandardAboutPanel:")] + updates + [
            .separator(),
            item("Hide \(appName)", "hide:", "h"),
            item("Hide Others", "hideOtherApplications:", "h", modifiers: [.command, .option]),
            item("Show All", "unhideAllApplications:"),
            .separator(),
            item("Quit \(appName)", "terminate:", "q")
        ])
        _ = addMenu("Edit", [
            item("Undo", "undo:", "z"),
            item("Redo", "redo:", "z", modifiers: [.command, .shift]),
            .separator(),
            item("Cut", "cut:", "x"),
            item("Copy", "copy:", "c"),
            item("Paste", "paste:", "v"),
            item("Select All", "selectAll:", "a")
        ])
        let reload = NSMenuItem(title: "Reload", action: #selector(reload), keyEquivalent: "r")
        reload.target = self
        _ = addMenu("View", [reload])
        NSApp.windowsMenu = addMenu("Window", [
            item("Close", "performClose:", "w"),
            item("Minimize", "performMiniaturize:", "m"),
            item("Zoom", "performZoom:"),
            .separator(),
            item("Bring All to Front", "arrangeInFront:")
        ])
        NSApp.mainMenu = main
    }

    private static let checkoutOfflinePage = offlinePage.replacingOccurrences(
        of: "check that Simmer is allowed in System Settings, General, Login Items &amp; Extensions.",
        with: "restart it in Terminal:<br><code>launchctl kickstart -k gui/$UID/com.simmer.checkout.web</code>")

    private static let offlinePage = """
        <!doctype html>
        <html lang="en">
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>Simmer</title>
        <style>
          :root { color-scheme: light dark; font: 15px system-ui; }
          body { margin: 0; min-height: 100vh; display: grid; place-items: center; }
          main { width: min(28rem, calc(100% - 3rem)); }
          p { line-height: 1.5; }
          code { overflow-wrap: anywhere; }
          button { font: inherit; padding: 5px 16px; }
        </style>
        <main>
          <h1>Starting Simmer…</h1>
          <p>Connecting to the Simmer background service. This can take a few seconds after the first start.</p>
          <p>If it stays like this, check that Simmer is allowed in System Settings, General, Login Items &amp; Extensions.</p>
          <button type="button" onclick="location.href = 'simmer-retry:'">Retry</button>
        </main>
        </html>
        """
}
