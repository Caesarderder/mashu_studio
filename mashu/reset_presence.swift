import Foundation
import LocalAuthentication

// Biometric-only policy: the application never asks for or receives a system password.
guard CommandLine.arguments.count == 2 else { exit(2) }
let context = LAContext()
context.localizedFallbackTitle = ""
var error: NSError?
guard context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &error) else { exit(3) }
if CommandLine.arguments[1] == "--check" { exit(0) }
let done = DispatchSemaphore(value: 0)
var allowed = false
context.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, localizedReason: CommandLine.arguments[1]) { ok, _ in
    allowed = ok
    done.signal()
}
guard done.wait(timeout: .now() + 90) == .success else { exit(4) }
exit(allowed ? 0 : 1)
