import AppKit

enum HandsRoutes {
    static func install(on s: HandsServer) {
        s.register("ping") { _ in ["pong": true, "pid": Int(ProcessInfo.processInfo.processIdentifier)] }
        s.register("permissions.status") { p in Permissions.status(p) }

        s.register("screen.info") { _ in Screen.info() }
        s.register("screen.capture") { p in try await Screen.capture(p) }
        s.register("screen.find_text") { p in try await Screen.findText(p) }
        s.register("screen.signature") { p in try await Screen.signature(p) }
        s.register("media.video_text") { p in try await Media.videoText(p) }

        s.register("input.click") { p in
            await Driving.begin()
            Input.click(at: p.point("point"), button: p.str("button") ?? "left", count: p.int("count") ?? 1, modifiers: p.str("modifiers"))
            return ["ok": true]
        }
        s.register("input.move") { p in
            await Driving.begin()
            guard let pt = p.point("point") else { throw HandsError("point required") }
            Input.move(to: pt)
            return ["ok": true]
        }
        s.register("input.mouse") { p in
            await Driving.begin()
            Input.mouseButton(down: p.str("state") == "down", button: p.str("button") ?? "left")
            return ["ok": true]
        }
        s.register("input.drag") { p in
            await Driving.begin()
            guard let a = p.point("from"), let b = p.point("to") else { throw HandsError("from/to required") }
            Input.drag(from: a, to: b, modifiers: p.str("modifiers"))
            return ["ok": true]
        }
        s.register("input.scroll") { p in
            await Driving.begin()
            Input.scroll(at: p.point("point"), direction: p.str("direction") ?? "down", amount: p.int("amount") ?? 3, modifiers: p.str("modifiers"))
            return ["ok": true]
        }
        s.register("input.type") { p in
            await Driving.begin()
            let text = p.str("text") ?? ""
            if p.bool("paste") == true || text.count > 120 { Input.paste(text) } else { Input.type(text) }
            return ["ok": true]
        }
        s.register("input.key") { p in
            await Driving.begin()
            try Input.key(p.str("combo") ?? "", repeatCount: p.int("repeat") ?? 1)
            return ["ok": true]
        }
        s.register("input.hold_key") { p in
            await Driving.begin()
            try Input.holdKey(p.str("combo") ?? "", seconds: p.double("seconds") ?? 1)
            return ["ok": true]
        }
        s.register("input.cursor") { _ in
            let c = Input.cursor
            return ["x": Int(c.x), "y": Int(c.y)]
        }

        s.register("ax.snapshot") { p in try AX.snapshot(p) }
        s.register("ax.act") { p in
            await Driving.begin()
            return try await AX.act(p)
        }
        s.register("ax.element_at") { p in try AX.elementAt(p) }
        s.register("ax.press_labels") { p in
            await Driving.begin()
            return try await AX.pressLabels(p)
        }
        s.register("ax.find") { p in try AX.find(p) }
        s.register("ax.locate") { p in try await AX.locate(p) }
        s.register("ax.view") { p in try AX.view(p) }
        s.register("ax.read") { p in try AX.read(p) }
        s.register("watch.start") { p in try await MainActor.run { try Watcher.shared.start(p) } }
        s.register("watch.stop") { _ in await MainActor.run { Watcher.shared.finish() } }
        s.register("watch.status") { _ in Watcher.shared.status() }
        s.register("watch.mark") { _ in try await MainActor.run { try Watcher.shared.mark() } }
        s.register("watch.note") { p in
            await MainActor.run { Watcher.shared.note(p.str("text") ?? "") }
            return ["ok": Watcher.shared.active]
        }
        s.register("dev.ancestry") { p in
            let app = try AX.resolveApp(p)
            let hits = AX.findByLabel(root: AX.windowRoot(app), pid: app.processIdentifier, label: p.str("label") ?? "", role: p.str("role"), limit: 4)
            return hits.map { (el, i) -> JSONObject in
                var chain: [String] = []
                var cur: AXUIElement? = el
                while let c = cur, chain.count < 30 {
                    let ci = AX.info(c)
                    chain.append("\(ci.role)[\(ci.frame.map { "\(Int($0.width))x\(Int($0.height))" } ?? "-")](\(ci.children.count))")
                    cur = AX.parent(c)
                }
                return ["role": i.role, "chain": chain]
            }
        }
        s.register("dev.locator") { p in
            guard let id = p.int("id") else { throw HandsError("id required") }
            return AX.locator(of: try AX.element(id).0).1
        }
        s.register("dev.user_input") { p in
            Input.tagEvents = !(p.bool("on") ?? false)
            return ["ok": true, "untagged": !Input.tagEvents]
        }
        s.register("ax.describe") { p in
            guard let id = p.int("id") else { throw HandsError("id required") }
            let (el, _) = try AX.live(id)
            return AX.describe(el)
        }
        s.register("ax.focused") { _ in AX.focused() }
        s.register("ax.menu") { p in
            if p.bool("list") != true { await Driving.begin() }
            return try AX.menu(p)
        }
        s.register("ax.window_frame") { p in try AX.setWindowFrame(p) }

        s.register("apps.list") { p in Apps.list(p) }
        s.register("apps.installed") { p in Apps.installedList(p) }
        s.register("apps.launch") { p in try await Apps.launch(p) }
        s.register("apps.activate") { p in try await Apps.activate(p) }
        s.register("apps.quit") { p in try Apps.quit(p) }
        s.register("apps.hide") { p in try Apps.hide(p) }
        s.register("apps.windows") { p in Apps.windows(p) }
        s.register("apps.open_url") { p in try await Apps.openURL(p) }
        s.register("apps.open_file") { p in try await Apps.openFile(p) }

        s.register("script.run") { p in
            let src = (p.str("source") ?? "").lowercased()
            if p.bool("drives") ?? (src.contains("keystroke") || src.contains("key code") || src.contains("click ")) {
                await Driving.begin()
            }
            return try await Script.run(p)
        }
        s.register("script.shortcut") { p in try await Script.shortcut(p) }

        s.register("clipboard.get") { p in Clipboard.get(p) }
        s.register("clipboard.set") { p in Clipboard.set(p) }

        s.register("context.capture") { _ in Context.capture() }
        s.register("ui.status_item") { _ in
            await MainActor.run { StatusBar.shared.debugInfo() }
        }
        s.register("ui.show") { p in
            await MainActor.run { PanelController.shared.show(focus: p.bool("focus") ?? true, captureContext: p.bool("context") ?? true) }
            return ["ok": true]
        }
        s.register("ui.hide") { _ in
            await MainActor.run { PanelController.shared.hide() }
            return ["ok": true]
        }
        s.register("ui.set_input") { p in
            await MainActor.run {
                AppState.shared.input = p.str("text") ?? ""
                PanelController.shared.show(focus: false, captureContext: false)
            }
            return ["ok": true]
        }
        s.register("ui.submit") { p in
            await MainActor.run {
                let st = AppState.shared
                if p.bool("new_session") == true { st.newSession() }
                if p.bool("no_context") == true { st.useContext = false }
                st.input = p.str("text") ?? ""
                st.submit()
            }
            return ["ok": true]
        }
        s.register("ui.state") { _ in
            await MainActor.run {
                let st = AppState.shared
                return [
                    "running": st.running, "brain_ready": st.brainReady, "brain_message": st.brainMessage, "footer": st.footer,
                    "approval": st.approval?.title ?? NSNull(),
                    "panel_frame": { let f = PanelController.shared.panel.frame; return [Int(f.minX), Int(f.minY), Int(f.width), Int(f.height)] }(),
                    "panel_visible": PanelController.shared.isVisible,
                    "tray": st.tray.map { ["id": $0.id, "title": $0.title, "running": $0.running, "unread": $0.unread] as JSONObject },
                    "items": st.items.map { ["kind": "\($0.kind)", "title": $0.title, "detail": $0.detail, "status": "\($0.status)", "via": $0.via] },
                ] as JSONObject
            }
        }
        s.register("ui.approve") { p in
            let decision = p.str("decision") ?? "deny"
            return await MainActor.run { () -> JSONObject in
                guard let a = AppState.shared.approval else { return ["ok": false, "error": "no approval is waiting"] }
                if decision != "deny" && ApprovalGate.needsAuth(a) {
                    return ["ok": false, "error": "This approval needs Touch ID or the Mac's password; it can't be approved remotely."]
                }
                a.reply(decision)
                return ["ok": true]
            }
        }
        s.register("voice.start") { _ in
            await MainActor.run { VoiceController.shared.start() }
            return ["ok": true]
        }
        s.register("voice.stop") { _ in
            await MainActor.run { VoiceController.shared.stop() }
            return ["ok": true]
        }
        s.register("voice.say") { p in
            let text = p.str("text") ?? ""
            await MainActor.run { VoiceEngine.shared.speak(text) { _ in } }
            return ["ok": true]
        }
        s.register("voice.inject") { p in
            guard let path = p.str("path") else { throw HandsError("path required") }
            try VoiceEngine.shared.inject(file: URL(fileURLWithPath: path))
            return ["ok": true]
        }
        s.register("voice.debug") { p in
            await MainActor.run {
                let v = VoiceController.shared
                if let d = p.bool("dry_run") { v.dryRun = d }
                if p.bool("reset") == true { VoiceEngine.shared.resetStats() }
                return ["stats": VoiceEngine.shared.stats(), "state": "\(v.state)", "input": AppState.shared.input,
                        "heard": v.dryHeard, "events": v.rawEvents] as JSONObject
            }
        }
        s.register("ui.resume") { p in
            let sid = p.str("session_id") ?? ""
            await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in
                BrainProcess.shared.request("sessions.turns", ["session_id": sid]) { resp in
                    let rows = ((resp["result"] as? JSONObject)?["turns"] as? [JSONObject]) ?? []
                    DispatchQueue.main.async {
                        AppState.shared.resume(sessionID: sid, turns: rows.map { ($0.str("text") ?? "", $0.str("answer") ?? "", $0.str("status") ?? "") })
                        c.resume()
                    }
                }
            }
            return ["ok": true]
        }
        s.register("brain.call") { p in
            let method = p.str("rpc") ?? ""
            let params = p["params"] as? JSONObject ?? [:]
            return await withCheckedContinuation { (c: CheckedContinuation<Any, Never>) in
                BrainProcess.shared.request(method, params) { resp in c.resume(returning: resp) }
            }
        }
        s.register("ui.settings") { p in
            let tab = p.int("tab")
            let connector = p.str("connector")
            await MainActor.run { SettingsWindow.shared.show(tab: tab, connector: connector) }
            return ["ok": true]
        }
        s.register("ui.history") { p in
            let tab = p.int("tab")
            await MainActor.run { HistoryWindow.shared.show(tab: tab) }
            return ["ok": true]
        }
        s.register("ui.session") { _ in
            await MainActor.run { ["session_id": AppState.shared.sessionID] as JSONObject }
        }
        s.register("voice.hotkey") { p in
            await MainActor.run { PanelController.shared.hotkey(pressed: p.bool("pressed") ?? true) }
            return ["ok": true]
        }
        s.register("voice.audio") { _ in
            await MainActor.run { VoiceController.shared.debugAudio() }
        }
        s.register("voice.parse") { p in
            await MainActor.run { VoiceController.shared.debugParse(p.str("text") ?? "") }
        }
        s.register("voice.standby") { _ in
            await MainActor.run { VoiceController.shared.enterStandby(hidePanel: false) }
            return ["ok": true]
        }
        s.register("voice.state") { _ in
            await MainActor.run {
                let v = VoiceController.shared
                return ["state": "\(v.state)", "hint": v.hint, "level": Double(v.level), "input": AppState.shared.input,
                        "speaking": VoiceEngine.shared.isSpeaking, "echo_cancel": VoiceEngine.shared.echoCancelling] as JSONObject
            }
        }
        s.register("ui.driving_label") { p in
            await MainActor.run { Driving.setLabel(p.str("text") ?? "") }
            return ["ok": true]
        }
    }
}
