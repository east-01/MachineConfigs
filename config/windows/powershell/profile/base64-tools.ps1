# Base64 is an encoding, not encryption.
function b64 {
    param(
        [Parameter(ValueFromPipeline = $true)]
        [string]$Text
    )

    process {
        if ($null -ne $Text) {
            [Convert]::ToBase64String(
                [Text.Encoding]::UTF8.GetBytes($Text)
            )
        }
    }
}

function b64d {
    param(
        [Parameter(ValueFromPipeline = $true)]
        [string]$Base64
    )

    process {
        if ($null -ne $Base64) {
            [Text.Encoding]::UTF8.GetString(
                [Convert]::FromBase64String($Base64)
            )
        }
    }
}
