import Darwin
import Foundation
import Security

// Bind a connected Unix stream to the running code, not to a claimed PID or path.
func trustedPeer(_ fd: Int32, expected: URL) -> Bool {
    var token = audit_token_t()
    var length = socklen_t(MemoryLayout.size(ofValue: token))
    var uid: uid_t = 0
    var gid: gid_t = 0
    guard getpeereid(fd, &uid, &gid) == 0, uid == getuid(),
          getsockopt(fd, SOL_LOCAL, LOCAL_PEERTOKEN, &token, &length) == 0,
          length == MemoryLayout.size(ofValue: token) else { return false }
    let attributes = [kSecGuestAttributeAudit: Data(bytes: &token, count: Int(length))] as CFDictionary
    var guest: SecCode?
    var installed: SecStaticCode?
    var running: SecStaticCode?
    var path: CFURL?
    let flags = SecCSFlags()
    guard SecCodeCopyGuestWithAttributes(nil, attributes, flags, &guest) == errSecSuccess,
          let guest, SecCodeCheckValidity(guest, flags, nil) == errSecSuccess,
          SecCodeCopyStaticCode(guest, flags, &running) == errSecSuccess, let running,
          SecCodeCopyPath(running, flags, &path) == errSecSuccess,
          let actual = path as URL?, actual.resolvingSymlinksInPath().path == expected.resolvingSymlinksInPath().path,
          SecStaticCodeCreateWithPath(expected as CFURL, flags, &installed) == errSecSuccess,
          let installed, SecStaticCodeCheckValidity(installed, flags, nil) == errSecSuccess
    else { return false }
    func identity(_ code: SecStaticCode) -> Data? {
        var info: CFDictionary?
        guard SecCodeCopySigningInformation(code, flags, &info) == errSecSuccess else { return nil }
        return (info as NSDictionary?)?[kSecCodeInfoUnique] as? Data
    }
    guard let signature = identity(installed) else { return false }
    return signature == identity(running)
}

@_cdecl("hestia_verify")
public func verify(_ fd: Int32, _ path: UnsafePointer<CChar>) -> Int32 {
    trustedPeer(fd, expected: URL(fileURLWithPath: String(cString: path))) ? 1 : 0
}

@_cdecl("hestia_session")
public func loginSession() -> UInt32 {
    var session: SecuritySessionId = 0
    return SessionGetInfo(callerSecuritySession, &session, nil) == errSecSuccess ? session : 0
}
