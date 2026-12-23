import AppKit
import CoreImage
import Darwin
import ImageIO

// Produce one display image off the UI thread. Never modify the JPEG used for inference.
final class PreviewRenderer {
  let context = CIContext(options: [.cacheIntermediates: false, .useSoftwareRenderer: true])
  let output = CGColorSpace(name: CGColorSpace.sRGB)!
  func render(_ data: Data) -> CGImage? {
    guard let image = CIImage(data: data, options: [.applyOrientationProperty: false]),
      image.extent.size == CGSize(width: 240, height: 240)
    else { return nil }
    let resized = image.clampedToExtent().applyingFilter(
      "CILanczosScaleTransform",
      parameters: [kCIInputScaleKey: 4.0, kCIInputAspectRatioKey: 1.0])
    let display = resized.applyingFilter(
      "CISharpenLuminance", parameters: [kCIInputSharpnessKey: 0.26])
    return context.createCGImage(
      display, from: CGRect(x: 0, y: 0, width: 960, height: 960),
      format: .RGBA8, colorSpace: output)
  }
}

let mint = NSColor(srgbRed: 0.45, green: 0.94, blue: 0.76, alpha: 1)
let dim = NSColor(srgbRed: 0.62, green: 0.68, blue: 0.74, alpha: 1)
let bg = NSColor(srgbRed: 0.055, green: 0.075, blue: 0.098, alpha: 1)
let panelFill = NSColor(srgbRed: 0.088, green: 0.12, blue: 0.15, alpha: 1)

func exact(_ fd: Int32, _ n: Int) -> Data? {
  var buf = Data(count: n)
  return buf.withUnsafeMutableBytes { (b: UnsafeMutableRawBufferPointer) -> Bool in
    var total = 0
    while total < n {
      let k = Darwin.recv(fd, b.baseAddress!.advanced(by: total), n - total, 0)
      if k <= 0 { return false }
      total += k
    }
    return true
  } ? buf : nil
}

func newConnection() -> Int32 {
  let fd = Darwin.socket(AF_UNIX, SOCK_STREAM, 0)
  if fd < 0 { return -1 }
  var address = sockaddr_un()
  address.sun_family = sa_family_t(AF_UNIX)
  let name = Array("reply.sock".utf8CString)
  withUnsafeMutableBytes(of: &address.sun_path) { dst in
    name.withUnsafeBytes { src in dst.copyBytes(from: src) }
  }
  let size = socklen_t(MemoryLayout<sockaddr_un>.stride)
  address.sun_len = UInt8(size)
  let rc = withUnsafePointer(to: &address) {
    $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { Darwin.connect(fd, $0, size) }
  }
  if rc != 0 {
    Darwin.close(fd)
    return -1
  }
  var yes: Int32 = 1
  setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, socklen_t(MemoryLayout<Int32>.size))
  var timeout = timeval(tv_sec: 10, tv_usec: 0)
  setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
  let req = Data("{\"op\":\"live_view\"}\n".utf8)
  let n = req.withUnsafeBytes { Darwin.send(fd, $0.baseAddress!, req.count, 0) }
  if n != req.count {
    Darwin.close(fd)
    return -1
  }
  return fd
}

final class FramePanel: NSView {
  var fit = false { didSet { needsDisplay = true } }
  var frameImage: NSImage? { didSet { needsDisplay = true } }
  override func draw(_ dirtyRect: NSRect) {
    let path = NSBezierPath(roundedRect: bounds, xRadius: 19, yRadius: 19)
    panelFill.setFill()
    path.fill()
    if let image = frameImage {
      NSGraphicsContext.saveGraphicsState()
      path.addClip()
      let dest = fit ? bounds : bounds.insetBy(dx: 66, dy: 66)
      NSBezierPath(roundedRect: dest, xRadius: fit ? 19 : 8, yRadius: fit ? 19 : 8).addClip()
      NSGraphicsContext.current?.imageInterpolation = .high
      image.draw(in: dest)
      NSGraphicsContext.restoreGraphicsState()
    } else {
      let cx = bounds.midX
      let cy = bounds.midY + 24
      for radius: CGFloat in [80, 132, 185] {
        NSColor.white.withAlphaComponent(0.048).setStroke()
        NSBezierPath(
          ovalIn: NSRect(x: cx - radius, y: cy - radius, width: radius * 2, height: radius * 2)
        ).stroke()
      }
      for x: CGFloat in [-1, 1] {
        for y: CGFloat in [-1, 1] {
          let mark = NSBezierPath()
          mark.move(to: NSPoint(x: cx + x * 56, y: cy + y * 35))
          mark.line(to: NSPoint(x: cx + x * 56, y: cy + y * 56))
          mark.line(to: NSPoint(x: cx + x * 35, y: cy + y * 56))
          mark.lineWidth = 2
          mark.lineCapStyle = .round
          mint.setStroke()
          mark.stroke()
        }
      }
      let sym = NSImage(systemSymbolName: "video", accessibilityDescription: nil)!
        .withSymbolConfiguration(NSImage.SymbolConfiguration(pointSize: 31, weight: .medium))!
      let rect = NSRect(x: cx - 23, y: cy - 15, width: 46, height: 30)
      let tinted = NSImage(size: rect.size)
      tinted.lockFocus()
      let area = NSRect(origin: .zero, size: rect.size)
      sym.draw(in: area)
      mint.setFill()
      area.fill(using: .sourceAtop)
      tinted.unlockFocus()
      tinted.draw(in: rect)
    }
  }
}

final class Viewer: NSObject, NSApplicationDelegate, NSWindowDelegate {
  var window: NSWindow!
  let screen = FramePanel(frame: NSRect(x: 22, y: 112, width: 440, height: 440))
  let button = NSButton()
  let zoom = NSSegmentedControl(
    labels: ["标准", "放大"], trackingMode: .selectOne, target: nil, action: nil)
  let hint = NSTextField(labelWithString: "")
  let status = NSTextField(labelWithString: "")
  let label = NSTextField(labelWithString: "")
  let fps = NSTextField(labelWithString: "")
  var fd: Int32 = -1
  var seq = 0
  var frames = 0
  var start = 0.0
  var latest = 0.0
  var expires = 0.0
  var root: NSView { window.contentView! }
  var configured = false
  let check = CommandLine.arguments.contains("--check-install")
  #if TEST_RENDER
    let test = CommandLine.arguments.contains("--render-test")
    let simulated = CommandLine.arguments.contains("--mock-stream")
  #else
    let test = false
    let simulated = false
  #endif
  func caption(
    _ field: NSTextField, _ text: String, _ box: NSRect, _ size: CGFloat,
    _ weight: NSFont.Weight, _ color: NSColor
  ) {
    field.frame = box
    field.stringValue = text
    field.textColor = color
    field.font = NSFont.systemFont(ofSize: size, weight: weight)
    root.addSubview(field)
  }
  func applicationDidFinishLaunching(_ notification: Notification) {
    if !test {
      let run = Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent(".local/run")
      var st = stat()
      if simulated {
        configured = FileManager.default.changeCurrentDirectoryPath(CommandLine.arguments.last!)
      } else if lstat(run.path, &st) == 0 && st.st_uid == getuid() && (st.st_mode & 0o077) == 0
        && (st.st_mode & S_IFMT) == S_IFDIR
      {
        configured = FileManager.default.changeCurrentDirectoryPath(run.path)
      }
    }
    if check {
      var st = stat()
      guard configured, lstat("reply.sock", &st) == 0,
        st.st_uid == getuid(), st.st_mode & S_IFMT == S_IFSOCK,
        st.st_mode & 0o077 == 0
      else { exit(2) }
      print("PASS private local socket location")
      NSApp.terminate(nil)
      return
    }
    window = NSWindow(
      contentRect: NSRect(x: 0, y: 0, width: 484, height: 624),
      styleMask: [.titled, .closable, .miniaturizable, .fullSizeContentView], backing: .buffered,
      defer: false)
    window.delegate = self
    window.title = "青柠视窗"
    window.titleVisibility = .hidden
    window.backgroundColor = bg
    window.titlebarAppearsTransparent = true
    window.appearance = NSAppearance(named: .darkAqua)
    window.isMovableByWindowBackground = true
    window.isReleasedWhenClosed = false
    window.sharingType = .none
    root.wantsLayer = true
    root.layer?.backgroundColor = bg.cgColor
    root.addSubview(screen)
    caption(
      NSTextField(labelWithString: ""), "青柠视窗", NSRect(x: 23, y: 567, width: 200, height: 26), 20,
      .semibold, .white)
    caption(status, "预览未开启", NSRect(x: 222, y: 569, width: 236, height: 21), 14, .medium, dim)
    status.alignment = .right
    caption(
      label, "唤醒小车后，点击下方开始预览", NSRect(x: 36, y: 210, width: 412, height: 25), 16, .medium, .white)
    label.alignment = .center
    caption(
      fps, "240 × 240   ·   局域网加密   ·   不录像", NSRect(x: 22, y: 75, width: 440, height: 21), 13,
      .regular, dim)
    fps.alignment = .left
    zoom.frame = NSRect(x: 336, y: 72, width: 130, height: 27)
    zoom.selectedSegment = 0
    zoom.target = self
    zoom.action = #selector(changeZoom)
    zoom.toolTip = "标准显示可减少小画面放大后的模糊。两种模式都显示完整视野。"
    root.addSubview(zoom)
    caption(hint, "可问青柠「你看到了什么？」", NSRect(x: 30, y: 132, width: 424, height: 22), 14, .medium, dim)
    hint.alignment = .center
    hint.isHidden = true
    button.frame = NSRect(x: 22, y: 20, width: 440, height: 45)
    button.isBordered = false
    button.wantsLayer = true
    button.layer?.cornerRadius = 13
    button.target = self
    button.action = #selector(toggle)
    root.addSubview(button)
    style(false)
    NSWorkspace.shared.notificationCenter.addObserver(
      self, selector: #selector(lock),
      name: NSWorkspace.sessionDidResignActiveNotification, object: nil)
    NSWorkspace.shared.notificationCenter.addObserver(
      self, selector: #selector(lock),
      name: NSWorkspace.willSleepNotification, object: nil)
    NSWorkspace.shared.notificationCenter.addObserver(
      self, selector: #selector(lock),
      name: NSWorkspace.screensDidSleepNotification, object: nil)
    DistributedNotificationCenter.default().addObserver(
      self, selector: #selector(lock),
      name: NSNotification.Name("com.apple.screenIsLocked"), object: nil)
    Timer.scheduledTimer(withTimeInterval: 0.35, repeats: true) { [weak self] _ in
      guard let me = self, me.fd >= 0 else { return }
      let age = ProcessInfo.processInfo.systemUptime - me.latest
      let left = Int(ceil(me.expires - ProcessInfo.processInfo.systemUptime))
      if left <= 0 {
        me.stop("本次预览结束，点击可重新开始")
        return
      }
      if left <= 15 && me.frames > 0 { me.status.stringValue = "●  还有 " + String(left) + " 秒结束" }
      if me.frames > 0 && age > 1.3 {
        me.screen.frameImage = nil
        me.hint.isHidden = true
        me.label.isHidden = false
        me.label.stringValue = "画面暂时中断"
      }
      if (me.frames > 0 && age > 3) || age > 10 { me.stop("连接超时，请重新唤醒小车") }
    }
    window.center()
    if test {
      capture(to: CommandLine.arguments.last!)
      NSApp.terminate(nil)
      return
    }
    if simulated {
      toggle()
      return
    }
    window.makeKeyAndOrderFront(nil)
    NSApp.activate(ignoringOtherApps: true)
  }
  func capture(to path: String) {
    root.layoutSubtreeIfNeeded()
    let rep = root.bitmapImageRepForCachingDisplay(in: root.bounds)!
    root.cacheDisplay(in: root.bounds, to: rep)
    try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: path))
  }
  func style(_ active: Bool) {
    let title = active ? "停止预览" : "开始预览"
    button.attributedTitle = NSAttributedString(
      string: title,
      attributes: [
        .font: NSFont.systemFont(ofSize: 16, weight: .semibold),
        .foregroundColor: active ? NSColor.white : bg,
      ])
    button.layer?.backgroundColor =
      (active ? NSColor(srgbRed: 0.78, green: 0.24, blue: 0.22, alpha: 1) : mint).cgColor
    button.setAccessibilityLabel(title)
  }
  @objc func changeZoom() {
    screen.fit = zoom.selectedSegment == 1
    hint.isHidden = screen.fit || screen.frameImage == nil
  }
  @objc func lock() { if fd >= 0 { stop("预览已关闭") } }
  func windowWillClose(_ notification: Notification) {
    lock()
    NSApp.terminate(nil)
  }
  func windowDidMiniaturize(_ notification: Notification) { lock() }
  func applicationWillTerminate(_ notification: Notification) { lock() }
  func applicationDidHide(_ notification: Notification) { lock() }
  func stop(_ message: String) {
    seq += 1
    if fd >= 0 {
      Darwin.shutdown(fd, SHUT_RDWR)
      fd = -1
    }
    screen.frameImage = nil
    hint.isHidden = true
    label.isHidden = false
    label.stringValue = message
    status.stringValue = "预览已关闭"
    status.textColor = dim
    fps.stringValue = "240 × 240   ·   局域网加密   ·   不录像"
    style(false)
    if simulated {
      print("simulated", frames, message)
      NSApp.terminate(nil)
    }
  }
  @objc func toggle() {
    if fd >= 0 {
      stop("已停止接收画面")
      return
    }
    guard configured else {
      stop("请从原安装目录打开青柠视窗")
      return
    }
    let link = newConnection()
    guard link >= 0 else {
      stop("Mac 语音服务未就绪")
      return
    }
    fd = link
    seq += 1
    let session = seq
    style(true)
    frames = 0
    start = ProcessInfo.processInfo.systemUptime
    latest = start
    expires = start + 294
    label.stringValue = "正在连接小车…"
    status.stringValue = "连接中"
    status.textColor = mint
    DispatchQueue.global(qos: .userInitiated).async {
      defer { Darwin.close(link) }
      var result = "连接已断开，预览已停止"
      let renderer = PreviewRenderer()
      while let data = exact(link, 4) {
        let n = data.reduce(0) { ($0 << 8) + Int($1) }
        if n == 0 {
          var e = Data()
          while let ch = exact(link, 1), ch[0] != 10 && e.count < 64 { e.append(ch) }
          let msg = String(decoding: e, as: UTF8.self)
          result =
            [
              "key": "预览配对尚未就绪", "offline": "请先唤醒小车，再开始预览", "busy": "另一个窗口正在查看",
              "firmware": "小车仍在使用单张拍照固件", "stopped": "相机已停用，请重新连接小车", "no_video": "没有收到画面，请再试一次",
            ][msg] ?? result
          break
        }
        guard n <= 65535, let bytes = exact(link, n),
          let cg = autoreleasepool(invoking: { renderer.render(bytes) })
        else { break }
        var keep = true
        DispatchQueue.main.sync {
          guard session == self.seq else {
            keep = false
            return
          }
          self.screen.frameImage = NSImage(cgImage: cg, size: NSSize(width: 960, height: 960))
          self.label.isHidden = true
          self.hint.isHidden = self.screen.fit
          self.frames += 1
          self.latest = ProcessInfo.processInfo.systemUptime
          let elapsed = self.latest - self.start
          if self.frames == 1 { self.start = self.latest }
          if self.expires - self.latest > 15 { self.status.stringValue = "●  实时预览" }
          if self.frames > 1 && elapsed > 0 {
            self.fps.stringValue = String(
              format: "240 × 240   ·   %.1f 帧/秒   ·   不录像", Double(self.frames - 1) / elapsed)
          }
          if self.simulated && self.frames == 15 {
            self.capture(to: CommandLine.arguments[2])
            self.zoom.selectedSegment = 1
            self.changeZoom()
            self.capture(to: CommandLine.arguments[2] + ".wide.png")
            self.stop("测试结束")
            keep = false
          }
        }
        if !keep { break }
      }
      DispatchQueue.main.async { [result] in if session == self.seq { self.stop(result) } }
    }
  }
}
let app = NSApplication.shared
let delegate = Viewer()
app.delegate = delegate
app.setActivationPolicy(
  delegate.test || delegate.simulated || delegate.check ? .prohibited : .regular)
app.run()
