# Windows Credential Manager through its API. `cmdkey` would put the password
# on a command line that other processes can read.
if (-not ('MachineConfigs.Credentials' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
namespace MachineConfigs {
    public static class Credentials {
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct CREDENTIAL {
            public uint Flags; public uint Type; public string TargetName; public string Comment;
            public System.Runtime.InteropServices.ComTypes.FILETIME LastWritten;
            public uint CredentialBlobSize; public IntPtr CredentialBlob; public uint Persist;
            public uint AttributeCount; public IntPtr Attributes; public string TargetAlias; public string UserName;
        }
        const uint DomainPassword = 2, LocalMachine = 2;
        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool CredReadW(string target, uint type, uint flags, out IntPtr credential);
        [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool CredWriteW(ref CREDENTIAL credential, uint flags);
        [DllImport("advapi32.dll")]
        static extern void CredFree(IntPtr buffer);

        // 0 when it exists, otherwise the Windows error. Windows never returns
        // the password of this credential type to callers.
        public static int Find(string target) {
            IntPtr found;
            if (!CredReadW(target, DomainPassword, 0, out found)) return Marshal.GetLastWin32Error();
            CredFree(found);
            return 0;
        }
        public static int Store(string target, string user, string password) {
            IntPtr blob = Marshal.StringToCoTaskMemUni(password);
            try {
                CREDENTIAL credential = new CREDENTIAL();
                credential.Type = DomainPassword; credential.TargetName = target; credential.UserName = user;
                credential.Comment = "Managed by MachineConfigs"; credential.Persist = LocalMachine;
                credential.CredentialBlob = blob; credential.CredentialBlobSize = (uint)(password.Length * 2);
                return CredWriteW(ref credential, 0) ? 0 : Marshal.GetLastWin32Error();
            } finally { Marshal.ZeroFreeCoTaskMemUnicode(blob); }
        }
    }
}
'@
}

# present, absent or unavailable (ERROR_NO_SUCH_LOGON_SESSION).
function Get-StoredCredentialState([string]$Target) {
    switch ([MachineConfigs.Credentials]::Find($Target)) {
        0 { 'present' }
        1168 { 'absent' }
        1312 { 'unavailable' }
        default { throw "Credential Manager error $_." }
    }
}

# Returns the error text, or nothing on success.
function Set-StoredCredential([string]$Target, [string]$User, [string]$Password) {
    $code = [MachineConfigs.Credentials]::Store($Target, $User, $Password)
    if ($code -ne 0) { (New-Object ComponentModel.Win32Exception $code).Message }
}
