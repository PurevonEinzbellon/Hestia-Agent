import Foundation

// A short-lived command-line shell. Never register a service or launch from PATH.
let arguments = Array(CommandLine.arguments.dropFirst())
if arguments.first == "--projections" {
    while let line = readLine() {
        guard let data = Data(base64Encoded: line),
              let p = Projection.read(data) else {
            print("rejected")
            continue
        }
        print(p.label + "|" + p.lockScreen)
    }
} else {
    let helper = Process()
    helper.executableURL = Bundle.main.bundleURL.appendingPathComponent(
        "Contents/Helpers/HestiaCore.app/Contents/MacOS/HestiaCore"
    )
    helper.arguments = arguments
    helper.environment = ProcessInfo.processInfo.environment.filter {
        ["HOME", "TMPDIR", "PATH"].contains($0.key)
    }
    do {
        try helper.run()
        helper.waitUntilExit()
        exit(helper.terminationStatus)
    } catch {
        FileHandle.standardError.write(Data("helper_launch_failed\n".utf8))
        exit(1)
    }
}
