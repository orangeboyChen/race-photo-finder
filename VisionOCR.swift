import AppKit
import Foundation
import ImageIO
import Vision

struct Hit: Encodable {
    let text: String
    let confidence: Float
    let exact: Bool
    let box: [Double]
}

func detect(_ image: CGImage, region: CGRect, full: CGRect, token: NSRegularExpression) throws -> [Hit] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["en-US"]
    request.usesLanguageCorrection = false
    request.minimumTextHeight = 0.006
    try VNImageRequestHandler(cgImage: image).perform([request])
    let observations = request.results ?? []
    return observations.flatMap { observation in
        observation.topCandidates(3).enumerated().flatMap { index, candidate in
            let text = candidate.string
            return token.matches(in: text, range: NSRange(text.startIndex..., in: text))
                .compactMap { match -> Hit? in
                    guard let range = Range(match.range, in: text) else { return nil }
                    let before = text[..<range.lowerBound].trimmingCharacters(in: .whitespaces)
                    let after = text[range.upperBound...].trimmingCharacters(in: .whitespaces)
                    let located = try? candidate.boundingBox(for: range)
                    let box = located?.boundingBox ?? observation.boundingBox
                    let neighboringDigit = observations.contains { other in
                        let neighbor = other.boundingBox
                        let gap = max(neighbor.minX - box.maxX, box.minX - neighbor.maxX)
                        guard other !== observation, abs(neighbor.midY - box.midY) < box.height * 0.45,
                              gap >= 0, gap < box.height * 0.6,
                              let nearby = other.topCandidates(1).first?.string else { return false }
                        return neighbor.midX < box.midX
                            ? nearby.last?.isNumber == true : nearby.first?.isNumber == true
                    }
                    let atTileEdge = region != full && (box.minX < 0.02 || box.maxX > 0.98)
                    return Hit(
                        text: String(text[range]),
                        confidence: candidate.confidence,
                        exact: index == 0 && before.last?.isNumber != true &&
                            after.first?.isNumber != true && !neighboringDigit && !atTileEdge,
                        box: [
                            (region.minX + box.minX * region.width) / full.width,
                            (region.minY + (1 - box.maxY) * region.height) / full.height,
                            box.width * region.width / full.width,
                            box.height * region.height / full.height,
                        ]
                    )
                }
        }
    }
}

func readBib(_ path: String, bib: String) throws -> [Hit] {
    guard bib.range(of: #"^[0-9]{1,10}$"#, options: .regularExpression) != nil,
          let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil)
    else { throw CocoaError(.fileReadCorruptFile) }

    let token = try NSRegularExpression(pattern: #"(?<![\p{L}\p{N}])"# + bib + #"(?![\p{L}\p{N}])"#)
    let full = CGRect(x: 0, y: 0, width: image.width, height: image.height)
    var hits = try detect(image, region: full, full: full, token: token)
    if !hits.contains(where: { $0.exact && $0.confidence >= 0.85 }) {
        for (x, y) in [(0.0, 0.0), (0.41, 0.0), (0.0, 0.41), (0.41, 0.41)] {
            let tile = CGRect(x: full.width * x, y: full.height * y,
                              width: full.width * 0.59, height: full.height * 0.59)
                .integral.intersection(full)
            if let crop = image.cropping(to: tile) {
                hits += try detect(crop, region: tile, full: full, token: token)
            }
        }
    }
    return hits.sorted {
        if $0.exact != $1.exact { return $0.exact }
        return $0.confidence > $1.confidence
    }
}

struct OCRInput: Decodable {
    let path: String
    let bib: String
}

struct OCROutput: Encodable {
    let hits: [Hit]?
    let error: String?
}

func serveOCR() {
    let decoder = JSONDecoder()
    let encoder = JSONEncoder()
    while let line = readLine() {
        autoreleasepool {
            var result: OCROutput
            do {
                let input = try decoder.decode(OCRInput.self, from: Data(line.utf8))
                let hits = try readBib(input.path, bib: input.bib)
                result = OCROutput(hits: hits, error: nil)
            } catch {
                let issue = error as NSError
                result = OCROutput(hits: nil, error: "\(issue.domain) (\(issue.code))")
            }
            if let reply = try? encoder.encode(result) {
                FileHandle.standardOutput.write(reply + Data([10]))
            }
        }
    }
}

let args = CommandLine.arguments
switch args.dropFirst().first {
case "choose":
    _ = NSApplication.shared
    NSApp.setActivationPolicy(.accessory)
    NSApp.activate(ignoringOtherApps: true)
    let panel = NSOpenPanel()
    panel.canChooseDirectories = true
    panel.canChooseFiles = false
    panel.allowsMultipleSelection = false
    panel.prompt = "Choose Photos Folder"
    if panel.runModal() == .OK, let url = panel.url {
        FileHandle.standardOutput.write(try JSONEncoder().encode(url.path))
    } else {
        print("null")
    }
case "ocr":
    serveOCR()
default:
    FileHandle.standardError.write(Data("Expected choose or ocr\n".utf8))
    exit(64)
}
