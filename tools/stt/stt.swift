// Apple の音声認識 (SpeechTranscriber, macOS 26 以降) で、音声ファイルを文字にする。
// 使い方: fcp-stt <音声ファイル.wav> [ロケール (既定 ja_JP)]
// 出力: 確定した結果を 1 行 1 件の JSON で標準出力へ。例: {"start":1.2,"end":2.8,"text":"ナイス"}
// 音声はこの Mac の中だけで処理する (言語データの取得は OS が行う)。
import AVFoundation
import Foundation
import Speech

@main
struct Main {
    static func main() async {
        let args = CommandLine.arguments
        guard args.count >= 2 else {
            FileHandle.standardError.write(Data("使い方: fcp-stt <音声ファイル> [ロケール]\n".utf8))
            exit(2)
        }
        let url = URL(fileURLWithPath: args[1])
        let locale = Locale(identifier: args.count >= 3 ? args[2] : "ja_JP")
        do {
            let transcriber = SpeechTranscriber(
                locale: locale, transcriptionOptions: [], reportingOptions: [],
                attributeOptions: [.audioTimeRange])
            if let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
                try await request.downloadAndInstall()
            }
            let analyzer = SpeechAnalyzer(modules: [transcriber])
            let file = try AVAudioFile(forReading: url)
            let collector = Task {
                for try await result in transcriber.results where result.isFinal {
                    var start = -1.0
                    var end = -1.0
                    for run in result.text.runs {
                        if let r = run.audioTimeRange {
                            if start < 0 { start = r.start.seconds }
                            end = r.end.seconds
                        }
                    }
                    // 時刻が取れなかった結果は出さない (0 秒の発話に見えてしまう)
                    if start < 0 { continue }
                    let item: [String: Any] = [
                        "start": start, "end": max(end, start),
                        "text": String(result.text.characters),
                    ]
                    if let data = try? JSONSerialization.data(withJSONObject: item),
                        let line = String(data: data, encoding: .utf8)
                    {
                        print(line)
                    }
                }
            }
            if let last = try await analyzer.analyzeSequence(from: file) {
                try await analyzer.finalizeAndFinish(through: last)
            } else {
                await analyzer.cancelAndFinishNow()
            }
            try await collector.value
        } catch {
            FileHandle.standardError.write(Data("エラー: \(error)\n".utf8))
            exit(1)
        }
    }
}
