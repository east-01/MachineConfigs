import Foundation
import Security

guard CommandLine.arguments.count == 5 else {
    fputs("Invalid secure Keychain helper arguments.\n", stderr)
    exit(2)
}
let operation = CommandLine.arguments[1]
let server = CommandLine.arguments[2]
let share = CommandLine.arguments[3]
let account = CommandLine.arguments[4]
let passwordData = FileHandle.standardInput.readDataToEndOfFile()

guard operation == "store", !server.isEmpty, !share.isEmpty,
      !account.isEmpty, !passwordData.isEmpty else {
    fputs("Invalid or empty Keychain input.\n", stderr)
    exit(2)
}

let query: [String: Any] = [
    kSecClass as String: kSecClassInternetPassword,
    kSecAttrServer as String: server,
    kSecAttrAccount as String: account,
    kSecAttrPath as String: "/\(share)",
    kSecAttrProtocol as String: kSecAttrProtocolSMB,
    kSecValueData as String: passwordData,
    kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlocked
]
let status = SecItemAdd(query as CFDictionary, nil)
if status == errSecDuplicateItem {
    let match: [String: Any] = [
        kSecClass as String: kSecClassInternetPassword,
        kSecAttrServer as String: server,
        kSecAttrAccount as String: account,
        kSecAttrPath as String: "/\(share)",
        kSecAttrProtocol as String: kSecAttrProtocolSMB
    ]
    let update = SecItemUpdate(match as CFDictionary, [
        kSecValueData as String: passwordData,
        kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlocked
    ] as CFDictionary)
    guard update == errSecSuccess else {
        fputs("Could not update the SMB credential in Keychain.\n", stderr)
        exit(4)
    }
} else if status != errSecSuccess {
    fputs("Could not store the SMB credential in Keychain.\n", stderr)
    exit(4)
}
