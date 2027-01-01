// macOS 27's on-device speech: SpeechAnalyzer + SpeechTranscriber + AnalyzerInputConverter.
// The system's own input-method dictation uses this stack, which does not depend on the old
// Dictation switch that SFSpeechRecognizer checks (error 201 when it is off).
import AVFoundation
import Speech

@available(macOS 27.0, *)
final class AnalyzerSpeech {
    let localeID: String
    private let transcriber: SpeechTranscriber
    private let analyzer: SpeechAnalyzer
    private let converter: AnalyzerInputConverter
    private let sequence: AsyncStream<AnalyzerInput>
    private let builder: AsyncStream<AnalyzerInput>.Continuation
    private var analysis: Task<Void, Never>?
    private var results: Task<Void, Never>?
    private var finalized = ""
    private var volatileText = ""

    /// Called on the main actor: the words heard so far (whole), and whether that was the last of them.
    var onWords: ((String, Bool) -> Void)?
    /// Called on the main actor once the result stream has ended.
    var onEnd: (() -> Void)?
    /// Called on the main actor with domain:code (or a short word) when analysis fails.
    var onError: ((String) -> Void)?

    init(localeID: String, transcriber: SpeechTranscriber, analyzer: SpeechAnalyzer, converter: AnalyzerInputConverter,
         sequence: AsyncStream<AnalyzerInput>, builder: AsyncStream<AnalyzerInput>.Continuation) {
        self.localeID = localeID
        self.transcriber = transcriber
        self.analyzer = analyzer
        self.converter = converter
        self.sequence = sequence
        self.builder = builder
    }

    func begin() {
        analysis = Task { [weak self] in
            guard let self else { return }
            do {
                _ = try await self.analyzer.analyzeSequence(self.sequence)
                try? await self.analyzer.finalizeAndFinishThroughEndOfInput()
            } catch {
                if !Task.isCancelled { self.report(error) }
            }
        }
        results = Task { [weak self] in
            guard let self else { return }
            do {
                for try await result in self.transcriber.results {
                    let piece = String(result.text.characters)
                    let isFinal = result.isFinal
                    await MainActor.run {
                        if isFinal { self.finalized += piece; self.volatileText = "" }
                        else { self.volatileText = piece }
                        let all = self.finalized + self.volatileText
                        self.onWords?(all, isFinal)
                    }
                }
                await MainActor.run { self.onEnd?() }
            } catch {
                if !Task.isCancelled { self.report(error) }
            }
        }
    }

    private func report(_ error: Error) {
        let failure = error as NSError
        let line = "\(failure.domain):\(failure.code)"
        Task { @MainActor in self.onError?(line) }
    }

    /// One microphone buffer, converted to what the analyzer takes. Called from the audio thread.
    func feed(_ buffer: AVAudioPCMBuffer) {
        if let inputs = try? converter.convert(buffer, at: nil) {
            for input in inputs { builder.yield(input) }
        }
    }

    /// Done listening: the rest of the audio flushes, then the results end.
    func end() { builder.finish() }

    /// Stopped for good (cancelled, or the session is over): no more results.
    func cancel() {
        analysis?.cancel()
        results?.cancel()
        builder.finish()
    }
}
