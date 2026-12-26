// Reads subtitle pictures as text with the Mac's own text recognition (nothing leaves the Mac).
//   read_pictures LANGUAGE [plain] < list-of-png-paths   ->  one JSON line per picture: {"file", "text", "sure"}
// plain: letter by letter, without the language's help.
// Ends with 3 and writes nothing when the recognition failed somewhere: a fresh start reads it well.
import Foundation
import ImageIO
import OSLog
import Vision

let language = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "en-US"
var files: [String] = []
while let line = readLine() { if !line.isEmpty { files.append(line) } }
var out = [String?](repeating: nil, count: files.count)
var failed = 0
let lock = NSLock()
let queue = OperationQueue()
queue.maxConcurrentOperationCount = 4      // (the Mac has other work)

func read(_ path: String) -> [String: Any] {
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(src, 0, nil) else { return ["file": path, "text": "", "sure": 0] }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = [language]
    request.usesLanguageCorrection = !CommandLine.arguments.dropFirst(2).contains("plain")
    do { try VNImageRequestHandler(cgImage: image).perform([request]) } catch { lock.lock(); failed += 1; lock.unlock() }
    // Pieces on the same height are one line, read left to right.
    var lines: [[(CGRect, String, Float)]] = []
    for r in (request.results ?? []).sorted(by: { $0.boundingBox.midY > $1.boundingBox.midY }) {
        guard let best = r.topCandidates(1).first else { continue }
        let piece = (r.boundingBox, best.string, best.confidence)
        if let last = lines.last?.first, abs(last.0.midY - piece.0.midY) < min(last.0.height, piece.0.height) / 2 {
            lines[lines.count - 1].append(piece)
        } else { lines.append([piece]) }
    }
    let text = lines.map { $0.sorted { $0.0.minX < $1.0.minX }.map(\.1).joined(separator: " ") }.joined(separator: "\n")
    return ["file": path, "text": text, "sure": Double(lines.flatMap { $0 }.map(\.2).min() ?? 0)]
}

for (i, f) in files.enumerated() {
    queue.addOperation {
        autoreleasepool {
            let line = (try? JSONSerialization.data(withJSONObject: read(f))).flatMap { String(data: $0, encoding: .utf8) }
            lock.lock(); out[i] = line; lock.unlock()
        }
    }
}
queue.waitUntilAllOperationsAreFinished()

// A part of it can fail (when the Neural Engine doesn't take its model) with no error here: it reads on, only worse
// ("tile" for "file"). Its own log says so. (seen: whether that log still speaks at all.)
var seen = false
if let store = try? OSLogStore(scope: .currentProcessIdentifier),
   let entries = try? store.getEntries(matching: NSPredicate(format: "subsystem == 'com.apple.TextRecognition'")) {
    for case let entry as OSLogEntryLog in entries {
        seen = true
        if entry.level == .error || entry.level == .fault { failed += 1 }
    }
}
if !seen && !files.isEmpty { FileHandle.standardError.write(Data("can't tell whether the recognition failed\n".utf8)) }
if failed > 0 {
    FileHandle.standardError.write(Data("the recognition failed \(failed) times\n".utf8))
    exit(3)
}
for line in out { print(line ?? "{}") }
