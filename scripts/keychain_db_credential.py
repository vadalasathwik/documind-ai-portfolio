#!/usr/bin/env python3
"""Read or store synthetic database passwords without putting them in argv."""

from __future__ import annotations

import re
import subprocess
import sys


SERVICE = "com.documind.ai.portfolio.synthetic-development.database"
ACCOUNTS = {"app": "documind_app", "migrator": "documind_migrator"}
SWIFT = r'''
import Foundation
import Security

func fail(_ message: String, _ status: OSStatus = errSecParam) -> Never {
    fputs("Keychain operation failed: \(message) (status \(status))\n", stderr)
    exit(1)
}

let input = FileHandle.standardInput.readDataToEndOfFile()
guard let request = try? JSONSerialization.jsonObject(with: input) as? [String: String],
      let action = request["action"],
      let account = request["account"],
      let service = request["service"] else {
    fail("invalid request")
}
let base: [String: Any] = [
    kSecClass as String: kSecClassGenericPassword,
    kSecAttrService as String: service,
    kSecAttrAccount as String: account,
]

if action == "store" {
    guard let secret = request["secret"], !secret.isEmpty else { fail("empty credential") }
    var query = base
    query[kSecValueData as String] = Data(secret.utf8)
    query[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
    let status = SecItemAdd(query as CFDictionary, nil)
    guard status == errSecSuccess else { fail("store", status) }
    print("stored")
} else if action == "read" {
    var query = base
    query[kSecReturnData as String] = true
    query[kSecMatchLimit as String] = kSecMatchLimitOne
    var result: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &result)
    guard status == errSecSuccess, let data = result as? Data,
          let secret = String(data: data, encoding: .utf8) else { fail("read", status) }
    FileHandle.standardOutput.write(Data(secret.utf8))
} else {
    fail("unsupported operation")
}
'''


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in {"store", "read"} or sys.argv[2] not in ACCOUNTS:
        print("Usage: keychain_db_credential.py {store|read} {app|migrator}", file=sys.stderr)
        return 2
    action, role = sys.argv[1:]
    secret = sys.stdin.buffer.read().decode("ascii") if action == "store" else ""
    if action == "store" and not re.fullmatch(r"[0-9a-f]{64}", secret):
        print("Refusing a missing or incorrectly formatted generated credential.", file=sys.stderr)
        return 2

    import json

    request = json.dumps({
        "action": action,
        "account": ACCOUNTS[role],
        "service": SERVICE,
        **({"secret": secret} if action == "store" else {}),
    }).encode("utf-8")
    result = subprocess.run(
        ["/usr/bin/swift", "-e", SWIFT],
        input=request,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        # Swift diagnostics contain status only; never echo request or secret.
        sys.stderr.buffer.write(result.stderr)
        return result.returncode
    sys.stdout.buffer.write(result.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
