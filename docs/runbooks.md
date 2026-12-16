# Machine setup runbooks

## Mack (macOS, Apple Silicon)

- Review the Dock order in `profiles/mack.json` (`desktop.pinned-apps`, `taskbar`). `--apply` makes the Dock's app side exactly that list and unpins everything else; folders such as Downloads stay. `--audit` names what would be unpinned. `--apply` saves the previous Dock settings and prints the command to restore them. To leave the Dock alone, remove `desktop.pinned-apps` from `configuration_includes` and `configuration_settings`.
- On the build workstation, run `.\Build-Distribution.ps1 -Profile mack` and review the generated archive and SHA-256 file.
- If Homebrew is missing, install Xcode Command Line Tools and Homebrew using their official interactive instructions first.
- On Mack, run the versioned USB installer (for example, `install1-4.sh` for version `0.1.4`). It verifies the archive and installs the bundle to `~/mcfg`; it does not install applications or apply configuration. Apps and configurations are one pool, converged by `--apply` in dependency order. The macOS tunnel flow requires WireGuard CLI tools, not the optional GUI app.
- Open and sign in to 1Password. In **Settings > Developer**, enable **Integrate with 1Password CLI**; then run `op vault list` in the same terminal and approve the integration prompt.
- Run `bash ~/mcfg/configuremachine.sh --bootstrap`.
- Create/confirm the `MachineConfigs` 1Password item `ssh_authorized_keys` (`content`) with the public keys allowed to log in to Mack, plus `smb_storage` (`username`, `password`) and `wireguard_server` (`public_key`, the TalosVPN server's public key).
- Run `bash ~/mcfg/configuremachine.sh --profile mack --dry-run` and review the execution order.
- Run `bash ~/mcfg/configuremachine.sh --profile mack --audit` for the read-only status of every app, configuration and readiness check. If 1Password is signed out, it asks: `t` signs in to test it, `s` or Enter skips it. A skipped check is listed but doesn't block convergence. Use `--non-interactive` to skip without being asked.
- Run `bash ~/mcfg/configuremachine.sh --profile mack --apply`; approve any 1Password, Keychain or Finder prompts and confirm the storage share mounts at `/Volumes/storage`. The run turns on Remote Login, sets Mack to never sleep, wake for network access, and restart after a power failure (sudo prompts), then prints the `ssh user@host.local` command to use.
- The WireGuard step either migrates the tunnel written by earlier bundles (`~/.config/wireguard/MachineConfigs-SMB.conf`; keeps its key and address, renames the old file) or enrolls a new one: register the client public key it prints on the WireGuard server and enter the assigned `10.8.0.x/32` address. It then installs the boot LaunchDaemon (the tunnel returns after reboots) and the endpoint-switch daemon. On the home LAN, `sudo "/Library/Application Support/MachineConfigs/wireguard/endpoint-switch.sh" --diagnostic TalosVPN vpn.wg.emullen.net 51821 192.168.8.10 149.28.74.138 10.8.0.10 20 12` should select `192.168.8.10:51821`; the log is `/Library/Logs/MachineConfigs/wireguard-endpoint-switch.log`.
- Over SSH (`ssh -t mack '…--apply'`), the 1Password desktop app is unreachable. If no CLI account is configured, `--apply` prompts for the sign-in address and email, then asks for the Secret Key with hidden terminal input and passes it only to the `op account add` process through `OP_SECRET_KEY`. `op` prompts directly for the password. It then signs in, keeps the session in memory for that run only, and signs out when the run ends. Audit remains read-only and only prints setup guidance. Set `MCFG_OP_SIGNIN=app` or `manual` to override SSH detection. If your account requires a hardware security key, use Screen Sharing and run `--apply` in a local Terminal instead.
- Before leaving the machine, confirm from another computer that `ssh` works. If the audit reports the firewall blocks all incoming connections, decide whether to turn that off in System Settings > Network > Firewall > Options. The audit's "Warnings" section says whether FileVault is on. If it is, an unplanned reboot needs a local unlock before SSH is available; for planned remote reboots use `sudo fdesetup authrestart`.
- Run `--audit` again; resolve everything under **Needs attention** before considering setup complete (exit code 0 means converged). Firefox, RustDesk and Xcode are checked by their file in `/Applications`. Anything under **Manual review** (for example Xcode when it isn't installed) doesn't block convergence; check it by hand.
- WireGuard: the first `--apply` records the client public key (`/etc/wireguard/TalosVPN.client-key`) and prints it; the server's peer entry must list exactly that key. If the audit later reports the key changed (DRIFT), register the new key on the server, then `sudo rm /etc/wireguard/TalosVPN.client-key` and rerun `--apply`.
- System preferences beyond the cataloged consumers are not configured by this phase.

## Windows (`winvm`, Windows 11 x64)

Nothing here has run on the VM yet. Take a VM snapshot before the first `-Apply`, and note results in `docs/specs/windows-target.md`.

### On the VM's host, with the VM shut down

Docker and Ubuntu need WSL 2, and inside a VM that needs nested virtualization. On a Hyper-V host, in an administrator PowerShell:

```powershell
Set-VMProcessor -VMName winvm -ExposeVirtualizationExtensions $true
```

Use the VM's name in Hyper-V if it isn't `winvm`. Other hypervisors have their own setting for this. Without it, everything else still works, and WSL, Docker and Ubuntu are reported as unresolved.

### Prepare the VM once

Use the VM's own desktop. The first two steps need PowerShell started as administrator.

1. Name the computer `winvm`. The configurator refuses any other name. It restarts the VM.

   ```powershell
   Rename-Computer -NewName winvm -Restart
   ```

2. Turn on the SSH server, for SCP delivery. With USB delivery you can skip this; `-Apply` does it later. The network must be **Private** in Settings, because Windows' SSH firewall rule covers only Private networks.

   ```powershell
   Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
   ```

   ```powershell
   Set-Service sshd -StartupType Automatic; Start-Service sshd
   ```

3. Install all Windows updates. Start menu pins need Windows 11 24H2 with KB5062660 or newer.
4. Python is installed by the Windows configurator's native PowerShell preflight when missing. Run the bootstrap once in a normal PowerShell window; this does not require administrator rights. Dry-run and audit remain read-only and will report Python as missing instead of installing it.

    ```powershell
    powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile winvm -Bootstrap
    ```

5. So that the managed PowerShell profile can load, allow local scripts for your user. The audit warns if this is missing; MachineConfigs never changes it.

   ```powershell
   Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
   ```

6. Confirm the `MachineConfigs` vault has the items Mack uses: `ssh_authorized_keys` (`content`), `smb_storage` (`username`, `password`) and `wireguard_server` (`public_key`).

### Build and deliver

- Review `profiles/winvm.json`, mainly the example taskbar and Start order.
- On the build workstation, with your Windows user name on the VM:

  ```powershell
  .\Build-Distribution.ps1 -Profile winvm -Bump patch -Delivery scp -SshTarget <user>@winvm
  ```

  SSH asks for your Windows account's password twice. A Windows Hello PIN doesn't work over SSH. The delivery installs the bundle to `%USERPROFILE%\mcfg` and prints the remote `-Apply` and `-Audit` commands. Selecting an application accepts its license, so read the application list in the build review.

### Apply

Run the first `-Apply` **at the VM's desktop**, in a normal (not administrator) PowerShell window in your home folder. Pins, the stored SMB credential and the 1Password app's approval need a desktop session. Windows asks for approval (UAC) once per administrator step.

```powershell
powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile winvm -DryRun
```

```powershell
powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile winvm -Apply
```

- The run uninstalls OneDrive and blocks its sync. It deletes no files. If Desktop, Documents or Pictures is stored in OneDrive, it stops for that item: turn off OneDrive's folder backup, check your files, then run `-Apply` again. On a fresh VM, skipping OneDrive's backup offer during Windows setup avoids this.
- The run sets up WSL and then reports "Restart Windows, then run apply again". Restart when the run has finished, then run `-Apply` again to install Docker and Ubuntu. Open both once: Ubuntu asks for a Linux user name and password, and Docker for its terms.
- The first run installs 1Password. Open it, sign in, and turn on **Settings > Developer > Integrate with 1Password CLI**. Then run `-Apply` again for the items that waited for it.
- The WireGuard step shows a new client public key. Register it on the server, then enter the assigned `10.8.0.x/32` address. Give the VM its own key and address; don't copy another machine's tunnel. If you stop here, the next `-Apply` continues with the same key.
- Sign out and back in to see the taskbar and Start order. Taskbar pins you made yourself stay; unpin them by hand.

### Check

```powershell
powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile winvm -Audit
```

- Resolve everything under **Needs attention**. Exit code 0 means converged. Ubuntu for WSL stays under **Manual review**. If a package is FAILED with "no program file at", check whether it works: if so, correct that package's inline `verify.files` in its `catalog/configs/` entry; otherwise reinstall it.
- Test SSH from another computer before you rely on it.
- Restart the VM. Without signing in, check that SSH answers and the tunnel is up. Then sign in and check that `Z:` opens.

## Linux

- No Linux machine profile exists. Linux bundles support Bash profile snippets only; applications, SSH, WireGuard, SMB and power settings report UNSUPPORTED.
