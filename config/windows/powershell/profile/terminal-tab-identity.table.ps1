# Windows Terminal tab identity: the table. Edit this file; the rules are in
# terminal-tab-identity.ps1. See docs/specs/terminal-tab-identity.md.
#
# Machines: logical machine name -> #RRGGBB for both local and SSH tabs.
# Aliases map Windows computer names to the same names used for SSH.
$global:TerminalTabIdentity = @{
    Default  = @{ Color = '#606060' }
    Aliases  = @{
        'Ethan-Laptop'  = 'laptop'
        'Ethan-Desktop' = 'desktop'
        'Ethan-Mini'    = 'mini'
    }
    Machines = @{
        talos   = '#1F6FB2'
        golth   = '#2E8B57'
        iris    = '#B8860B'
        desktop = '#6A4C93'
        laptop  = '#C0607A'
        mini    = '#2A9D8F'
        mack    = '#7A7A7A'
        winvm   = '#C2571A'
    }
}
