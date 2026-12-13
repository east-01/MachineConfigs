# Windows Terminal tab identity: the table. Edit this file; the rules are in
# terminal-tab-identity.ps1. See docs/specs/terminal-tab-identity.md.
#
# Machines: SSH alias or hostname (as in config/ssh/extended.conf, matched
# case-insensitively) -> tab color while `ssh` to it runs. Colors are #RRGGBB.
# Default.Color applies to hosts not listed; $null leaves the color alone.
# Directories: folder -> color while the current directory is in it (the
# longest match wins). The tab is titled with the folder's name; for another
# title use @{ Color = '#RRGGBB'; Title = 'name' } as the value.
$global:TerminalTabIdentity = @{
    Admin    = @{ Prefix = 'ADMIN'; Color = '#8B1A1A' }
    Default  = @{ Color = $null }
    Machines = @{
        talos   = '#1F6FB2'
        golth   = '#2E8B57'
        iris    = '#B8860B'
        desktop = '#6A4C93'
        laptop  = '#C0607A'
        mini    = '#2A9D8F'
        mack    = '#7A7A7A'
    }
    Directories = @{
        'C:\Sync\HomelabMCP'     = '#5B8C2A'
        'C:\Sync\MachineConfigs' = '#3B5BA5'
        'C:\Sync\ManifestsTalos' = '#C2571A'
        'C:\Sync\PEAT'           = '#7B3FA0'
        'Z:\Prog\Scripts'        = '#4A6670'
        'Z:\Prog\Bukkit'         = '#9C6B30'
        'Z:\Prog\Unity'          = '#5A5A8C'
        'Z:\Prog\Python'         = '#2F7F9F'
        'Z:\Prog\Web'            = '#A8434F'
    }
}
