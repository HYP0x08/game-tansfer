// Draws the app icon: a game controller whose buttons are an arrow, because the game moves on to the Mac.
//   make_icon <folder.iconset>      writes the ten pictures that `iconutil -c icns` wants
// build_app.sh compiles and runs this. Everything is drawn here: Apple's SF Symbols may not be used in app icons.
import AppKit

/// Draws on a canvas of 1024 x 1024 points, y up. Apple's grid for Mac icons: a tile of 824 points in the middle.
func draw(in context: CGContext) {
    let tile = CGPath(roundedRect: CGRect(x: 100, y: 100, width: 824, height: 824), cornerWidth: 186, cornerHeight: 186,
                      transform: nil)
    let color = { (r: CGFloat, g: CGFloat, b: CGFloat) in CGColor(srgbRed: r, green: g, blue: b, alpha: 1) }
    let (top, bottom) = (color(0.26, 0.62, 1), color(0.29, 0.25, 0.86))

    context.saveGState()
    context.setShadow(offset: CGSize(width: 0, height: -10), blur: 24, color: CGColor(gray: 0, alpha: 0.3))
    context.addPath(tile)
    context.setFillColor(bottom)
    context.fillPath()
    context.restoreGState()

    context.saveGState()
    context.addPath(tile)
    context.clip()
    let gradient = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB), colors: [top, bottom] as CFArray, locations: [0, 1])!
    context.drawLinearGradient(gradient, start: CGPoint(x: 512, y: 924), end: CGPoint(x: 512, y: 100), options: [])
    context.restoreGState()

    // The controller, one half and its mirror image. They overlap a little, or a thin line would show in the middle.
    context.setFillColor(CGColor(gray: 1, alpha: 1))
    for side in [-1, 1] as [CGFloat] {
        let at = { (x: CGFloat, y: CGFloat) in CGPoint(x: 512 + side * x, y: y) }
        context.move(to: at(-2, 696))
        context.addLine(to: at(160, 696))
        context.addCurve(to: at(296, 566), control1: at(238, 696), control2: at(280, 648))  // shoulder
        context.addCurve(to: at(340, 392), control1: at(314, 500), control2: at(332, 446))  // outside of the grip
        context.addCurve(to: at(270, 300), control1: at(348, 336), control2: at(318, 298))  // its end
        context.addCurve(to: at(196, 352), control1: at(236, 301), control2: at(216, 322))
        context.addCurve(to: at(112, 420), control1: at(170, 392), control2: at(152, 420))  // inside
        context.addLine(to: at(-2, 420))
        context.closePath()
        context.fillPath()
    }

    // The cross on the left, the arrow on the right.
    let ink = color(0.27, 0.36, 0.91)
    context.setStrokeColor(ink)
    context.setLineCap(.round)
    context.setLineJoin(.round)
    context.setLineWidth(44)
    let cross = CGPoint(x: 372, y: 566), arrow = CGPoint(x: 648, y: 566), arm: CGFloat = 60
    context.move(to: CGPoint(x: cross.x - arm, y: cross.y))
    context.addLine(to: CGPoint(x: cross.x + arm, y: cross.y))
    context.move(to: CGPoint(x: cross.x, y: cross.y - arm))
    context.addLine(to: CGPoint(x: cross.x, y: cross.y + arm))
    context.move(to: CGPoint(x: arrow.x - 76, y: arrow.y))
    context.addLine(to: CGPoint(x: arrow.x + 72, y: arrow.y))
    context.move(to: CGPoint(x: arrow.x + 12, y: arrow.y + 60))
    context.addLine(to: CGPoint(x: arrow.x + 72, y: arrow.y))
    context.addLine(to: CGPoint(x: arrow.x + 12, y: arrow.y - 60))
    context.strokePath()
}

func picture(_ pixels: Int) -> Data? {
    guard let context = CGContext(data: nil, width: pixels, height: pixels, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
    context.interpolationQuality = .high
    context.scaleBy(x: CGFloat(pixels) / 1024, y: CGFloat(pixels) / 1024)
    draw(in: context)
    return context.makeImage().flatMap { NSBitmapImageRep(cgImage: $0).representation(using: .png, properties: [:]) }
}

guard CommandLine.arguments.count == 2 else {
    FileHandle.standardError.write(Data("usage: make_icon <folder.iconset>\n".utf8))
    exit(64)
}
let folder = URL(fileURLWithPath: CommandLine.arguments[1])
do {
    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    for size in [16, 32, 128, 256, 512] {
        for scale in [1, 2] {
            let name = "icon_\(size)x\(size)" + (scale == 2 ? "@2x" : "") + ".png"
            try picture(size * scale)?.write(to: folder.appendingPathComponent(name))
        }
    }
} catch {
    FileHandle.standardError.write(Data("make_icon: \(error.localizedDescription)\n".utf8))
    exit(1)
}
