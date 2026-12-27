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

## Windows (Windows 11 x64)

These steps work for any Windows profile in `profiles/` (for example `winvm` or `desktop`). In the commands, replace `<profile>` with the profile ID, `<hostname>` with that profile's `identity.hostname`, and `<user>` with your Windows user name on the target. Run every target command in a normal (not administrator) PowerShell window in your home folder unless a step says otherwise.

0. **Before resetting a machine, save what a reinstall can't recreate.**
   - **SSH identity:** copy `%USERPROFILE%\.ssh\id_ed25519` and `id_ed25519.pub` into the `machine-secrets` root, in the folder named by the profile's `ssh.identity` `source_path` (for `winvm` profiles, `Z:\Documents\MachineSecrets\sshkeys\winvm\`). In the profile, set `ssh.identity` to `"mode": "existing"` so the reinstall imports the same key and the hub keeps accepting it.
   - **WireGuard address:** write down the machine's `10.8.0.x/32` VPN address. The private key is held by WireGuard's service and can't be exported, so the reinstall creates a new key; reuse the address and replace the old key on the server.
   - **Unison:** run a final sync, so the hub's ledger is up to date and nothing is left in the local spool. Save `%APPDATA%\unisonw\config.ini`. Your `.prf` profiles are reinstalled by `unison.profiles` from `Z:\Documents\UnisonProfiles`; save any you changed only on this machine (normally in `%USERPROFILE%\.unison`). MachineConfigs doesn't create these.
   - **WSL:** if Ubuntu holds anything you need, export it: `wsl --export Ubuntu <path>\ubuntu.tar`.
   - **Your files:** Desktop, Documents, Downloads, Pictures, and the `%USERPROFILE%\OneDriveOld` archive if it holds anything you want.
   - **Nothing else:** applications, settings and secrets come back from the profile and 1Password.
   - **On a VM:** take a snapshot before resetting, and another before the first `-Apply`.

0a. **For a VM only, turn on nested virtualization** (once, on the host, with the VM shut down).
   - WSL, Docker and Ubuntu need it. Without it everything else still works, and those three are reported as unresolved.
   - Hyper-V, in an administrator PowerShell on the host (use the VM's name in Hyper-V):

     ```powershell
     Set-VMProcessor -VMName <vm-name> -ExposeVirtualizationExtensions $true
     ```

   - Other hypervisors have their own setting. Skip this step on a physical PC.

1. **Prepare Windows** (once, at the machine's desktop).
   - Install all Windows updates. Start menu pins need Windows 11 24H2 with KB5062660 or newer.
   - During setup, skip OneDrive's offer to back up your folders. This avoids a stop in step 6.
   - For SCP delivery only, turn on the SSH server in an administrator PowerShell, and set the network to **Private** in Settings (Windows' SSH firewall rule covers only Private networks). With USB delivery, skip this; `-Apply` does it later.

      ```powershell
      Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
      ```

      ```powershell
      Set-Service sshd -StartupType Automatic; Start-Service sshd
      ```

   - Name the computer `<hostname>`, in an administrator PowerShell. The configurator refuses any other name. This restarts the machine.

      ```powershell
      Rename-Computer -NewName <hostname> -Restart
      ```

2. **Check the inputs on the build workstation.**
   - Review `profiles/<profile>.json`: its groups, the taskbar and Start order, and the `ssh.identity` mode. Use `generate` for a machine's first install, and `existing` once its key is saved (step 0).
   - Review the apps `windows.clear-apps` will remove: its `remove` list and `remove_dropped_packages`. Use `mcfg audit -v` to list IDs under "Unmanaged on this machine". See [Clearing apps](specs/clear-apps.md).
   - The `MachineConfigs` vault in 1Password has the items the profile uses: `ssh_authorized_keys` (`content`), `smb_storage` (`username`, `password`), `wireguard_server` (`public_key`) and, for `power.remote-shutdown`, `remote_shutdown` (`public_key`).
   - `distpy/source-roots.json` maps this workstation's `scripts` and `machine-secrets` roots, and those folders are reachable (for example, `Z:` is mounted).

3. **Build and deliver the bundle** from the build workstation.

   ```powershell
   .\Build-Distribution.ps1 -Profile <profile> -Bump patch -Delivery scp -SshTarget <user>@<hostname>
   ```

   - Use `-Delivery usb` to copy it to a USB drive instead. Then extract it to `%USERPROFILE%\mcfg` on the target.
   - SSH asks for the Windows account's password twice. A Windows Hello PIN doesn't work over SSH.
   - Read the application list in the build review: selecting an application accepts its license.
   - The bundle lands in `%USERPROFILE%\mcfg`, and the delivery prints the remote `-Apply` and `-Audit` commands.

4. **Bootstrap the target** (installs Python when it's missing; no administrator rights needed).

   ```powershell
   powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile <profile> -Bootstrap
   ```

5. **Review the dry run.** It changes nothing and lists what will run, in order.

   ```powershell
   powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile <profile> -DryRun
   ```

6. **Apply, at the machine's desktop.** Pins, the stored SMB credential and the 1Password app's approval need a desktop session. Windows asks for approval (UAC) once per administrator step. Run `-Apply` again after each stop below until nothing is left to do.
   - After initial setup, open a new PowerShell window and run [mcfg status](features/mcfg.md). Use `mcfg apply` for remaining desktop work after an SSH run, or `mcfg apply -Full` to revalidate everything.

   ```powershell
   powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile <profile> -Apply
   ```

   - **OneDrive:** it's uninstalled and its sync blocked. Then your user folders go back to their standard places (`%USERPROFILE%\Desktop`, `Documents`, `Pictures`…), and anything else left in OneDrive folders is archived in `%USERPROFILE%\OneDriveOld`. If a file exists in both places, the run asks: resolve it by hand and press Enter, or press `m` to keep the OneDrive copy in `OneDriveOld`. Sign out and back in afterwards so Explorer uses the restored folders.
   - **Other apps:** after OneDrive, the run removes the apps listed in `remove`, and, with `remove_dropped_packages`, packages MachineConfigs installed that the profile no longer selects. The first time, it lists the profile's packages already on the machine and asks whether to add them to its install record. Answer `y` on a machine MachineConfigs set up from scratch.
   - **1Password:** the first run installs it. Open it, sign in, and turn on **Settings > Developer > Integrate with 1Password CLI**. Items that need secrets wait until then.
   - **WireGuard:** the run shows the new client public key. Register it on the server, replacing the machine's old key after a reset, then enter the `10.8.0.x/32` address. Give each machine its own key and address. If you stop here, the next `-Apply` continues with the same key.
   - **SSH identity:** with `generate`, the run creates a key, asks for its passphrase and prints the public key. With `existing`, it imports the saved pair. Either way, `ssh-agent` then asks for the passphrase.
   - **Unison hub:** after a new key, add its public key to the hub's `authorized_keys` (for example `talos`). Your Unison profiles are copied into `%USERPROFILE%\.unison` from the build machine's `Z:\Documents\UnisonProfiles`. Then restore or write `%APPDATA%\unisonw\config.ini` and any other `.prf` files. Unison stays blocked until the hub login works.
   - **WSL:** when prompted, restart and sign in. Setup resumes in a terminal. If needed run `mcfg resume`. After installation run `wsl -d Ubuntu` to create a Linux username and password, then `mcfg apply -Only package.wsl-ubuntu` to verify. Open Docker once to accept its terms.
   - **Applications:** some installers and first launches ask for their own sign-in or license. Accept or skip them, then apply again. Some vendor installers have failed or installed nothing when run over SSH (Unity Hub on winvm); run `-Apply` at the desktop for them.
   - **Pins:** sign out and back in to see the taskbar and Start order. Pins you added yourself stay; remove them by hand.

7. **Check the result.**

   ```powershell
   powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile <profile> -Audit
   ```

   - Resolve everything under **Needs attention**. Exit code 0 means converged. Ubuntu for WSL stays under **Manual review**.
   - A package that is FAILED with "no program file at": if it works, correct its `verify.files` in `catalog/configs/`; otherwise reinstall it.
   - Test SSH into the machine from another computer.
   - Restart. Without signing in, check that SSH answers and the tunnel is up. Then sign in and check that `Z:` opens.

8. **Finish a first install.**
   - If the SSH key was generated, save it as in step 0 and switch the profile to `"mode": "existing"`.
   - Record what ran, on which Windows build, and the result in the test record in `docs/specs/windows-target.md`.

## Linux

- No Linux machine profile exists. Linux bundles support Bash profile snippets only; applications, SSH, WireGuard, SMB and power settings report UNSUPPORTED.
