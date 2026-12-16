// Local child process. Only receives a verified working copy or a capability request.
// Speech consumes an existing recording with an already installed on-device model.
import AVFoundation
import CoreMedia
import Foundation
import ImageIO
import Vision
#if compiler(>=6.2) && canImport(Speech)
import Speech
#endif

enum MediaError: Error { case arguments, language, unavailable, image, audio, interval }

func output(_ object: [String: Any]) throws {
    var data = try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
    data.append(10)
    FileHandle.standardOutput.write(data)
}

func visionRequest() -> VNRecognizeTextRequest {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    return request
}

func visionLanguages(_ request: VNRecognizeTextRequest) throws -> [String] {
    if #available(macOS 12, *) {
        return try request.supportedRecognitionLanguages()
    }
    throw MediaError.unavailable
}

func vision(_ url: URL, _ language: String) throws {
    let request = visionRequest()
    let languages = try visionLanguages(request)
    guard languages.contains(language) else { throw MediaError.language }
    request.recognitionLanguages = [language]
    let options = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                   kCGImageSourceCreateThumbnailWithTransform: true,
                   kCGImageSourceThumbnailMaxPixelSize: 4096] as CFDictionary
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options) else {
        throw MediaError.image
    }
    try output(["type": "header", "engine": "vision", "revision": request.revision,
                "language": language, "corrected": false, "orientation": "display",
                "frame": 0, "frames": CGImageSourceGetCount(source),
                "width": image.width, "height": image.height])
    try VNImageRequestHandler(cgImage: image, orientation: .up).perform([request])
    for result in request.results ?? [] {
        guard let chosen = result.topCandidates(1).first else { throw MediaError.image }
        let box = result.boundingBox
        func unit(_ v: CGFloat) -> Int { min(1_000_000, max(0, Int((v * 1_000_000).rounded()))) }
        let region = [unit(box.minX), unit(1-box.maxY), unit(box.maxX), unit(1-box.minY)]
        try output(["type": "caption", "text": chosen.string,
                    "confidence": chosen.confidence, "rect_ppm": region])
    }
}

#if compiler(>=6.2) && canImport(Speech)
@available(macOS 26, *)
func installed() async -> [String] {
    guard SpeechTranscriber.isAvailable else { return [] }
    return await SpeechTranscriber.installedLocales.map { $0.identifier }.sorted()
}

@available(macOS 26, *)
func recognize(_ url: URL, _ language: String) async throws {
    guard await installed().contains(language) else { throw MediaError.unavailable }
    let file = try AVAudioFile(forReading: url)
    guard file.length > 0 else { throw MediaError.audio }
    let transcriber = SpeechTranscriber(locale: Locale(identifier: language),
        transcriptionOptions: [], reportingOptions: [], attributeOptions: [.audioTimeRange])
    let analyzer = SpeechAnalyzer(modules: [transcriber])
    try output(["type": "header", "engine": "speech", "language": language,
                "frames": file.length, "sample_rate": file.processingFormat.sampleRate])
    let receive = Task {
        for try await result in transcriber.results where result.isFinal {
            let range = result.range
            guard range.isValid, range.start.isNumeric, range.end.isNumeric,
                  range.duration > .zero else { throw MediaError.interval }
            var tokens = [[String:Any]]()
            for run in result.text.runs {
                guard let stamp = run.audioTimeRange, stamp.isValid, stamp.start.isNumeric,
                      stamp.end.isNumeric else { continue }
                tokens.append(["text": String(result.text[run.range].characters),
                               "time": [stamp.start.value, Int64(stamp.start.timescale),
                                        stamp.end.value, Int64(stamp.end.timescale)]])
            }
            try output(["type": "caption", "text": String(result.text.characters), "tokens": tokens,
                        "time": [range.start.value, Int64(range.start.timescale),
                                 range.end.value, Int64(range.end.timescale)]])
        }
    }
    do {
        if let end = try await analyzer.analyzeSequence(from: file) {
            try await analyzer.finalizeAndFinish(through: end)
        } else {
            await analyzer.cancelAndFinishNow()
        }
        try await receive.value
    } catch {
        receive.cancel()
        await analyzer.cancelAndFinishNow()
        throw error
    }
}
#endif

@main struct OfflineMedia {
    static func main() async {
        let args = CommandLine.arguments
        do {
            if args.count == 2 && args[1] == "status" {
                var speech = [String]()
                var supported = false
                #if compiler(>=6.2) && canImport(Speech)
                if #available(macOS 26, *) {
                    supported = SpeechTranscriber.isAvailable
                    speech = await installed()
                }
                #endif
                try output(["protocol": 1, "vision": try visionLanguages(visionRequest()),
                            "speech_available": supported, "speech": speech,
                            "system": ProcessInfo.processInfo.operatingSystemVersionString])
                return
            }
            guard args.count == 4 else { throw MediaError.arguments }
            let file = URL(fileURLWithPath: args[3])
            switch args[1] {
            case "vision": try vision(file, args[2])
            case "speech":
                #if compiler(>=6.2) && canImport(Speech)
                if #available(macOS 26, *) {
                    try await recognize(file, args[2])
                } else { throw MediaError.unavailable }
                #else
                throw MediaError.unavailable
                #endif
            default: throw MediaError.arguments
            }
            try output(["type": "complete"])
        } catch {
            let failure = error as NSError
            try? output(["type": "error", "domain": failure.domain, "code": failure.code])
            exit(1)
        }
    }
}
