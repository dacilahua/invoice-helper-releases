import Foundation
import Vision

guard CommandLine.arguments.count == 2 else {
    fputs("Usage: vision_ocr <image-path>\n", stderr)
    exit(2)
}

let imageURL = URL(fileURLWithPath: CommandLine.arguments[1])
guard FileManager.default.isReadableFile(atPath: imageURL.path) else {
    fputs("Unable to load image\n", stderr)
    exit(3)
}

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.recognitionLanguages = ["zh-Hans", "en-US"]
request.usesLanguageCorrection = true
if #unavailable(macOS 13.0) {
    request.revision = VNRecognizeTextRequestRevision2
}

do {
    // VNImageRequestHandler(url:) honors EXIF orientation metadata automatically.
    try VNImageRequestHandler(url: imageURL, options: [:]).perform([request])
} catch {
    fputs("Vision OCR failed: \(error)\n", stderr)
    exit(4)
}

// Group observations into visual lines using a strict weak ordering first
// (avoid non-transitive comparators in Swift sort).
let byTopDown = (request.results ?? []).sorted { left, right in
    if left.boundingBox.midY != right.boundingBox.midY {
        return left.boundingBox.midY > right.boundingBox.midY
    }
    return left.boundingBox.minX < right.boundingBox.minX
}

var lines: [[VNRecognizedTextObservation]] = []
for obs in byTopDown {
    if var currentLine = lines.last,
       let anchor = currentLine.first,
       abs(anchor.boundingBox.midY - obs.boundingBox.midY) <= 0.015 {
        currentLine.append(obs)
        lines[lines.count - 1] = currentLine
    } else {
        lines.append([obs])
    }
}

for line in lines {
    let ordered = line.sorted { $0.boundingBox.minX < $1.boundingBox.minX }
    for observation in ordered {
        if let candidate = observation.topCandidates(1).first {
            print(candidate.string)
        }
    }
}
