// Deterministic test input. No screen capture, font downloads or image files are read.
import CoreGraphics
import CoreText
import Foundation
import ImageIO

let path = URL(fileURLWithPath: CommandLine.arguments[1])
let context = CGContext(data: nil, width: 1280, height: 280, bitsPerComponent: 8, bytesPerRow: 0,
                        space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
context.setFillColor(gray: 1, alpha: 1)
context.fill(CGRect(x: 0, y: 0, width: 1280, height: 280))
context.textPosition = CGPoint(x: 110, y: 96)
let attributes = [kCTFontAttributeName: CTFontCreateWithName("Helvetica-Bold" as CFString, 108, nil)] as CFDictionary
let text = CFAttributedStringCreate(nil, CommandLine.arguments[2] as CFString, attributes)!
CTLineDraw(CTLineCreateWithAttributedString(text), context)
let destination = CGImageDestinationCreateWithURL(path as CFURL, "public.png" as CFString, 1, nil)!
CGImageDestinationAddImage(destination, context.makeImage()!, nil)
if !CGImageDestinationFinalize(destination) { exit(1) }
