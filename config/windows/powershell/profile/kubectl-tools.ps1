# kubectl aliases and helpers from the existing PowerShell profile.
Set-Alias k kubectl

function kgp {
    k get pods @args
}

function getns {
    $Namespace = k config view --minify --output "jsonpath={.contexts[0].context.namespace}"
    Write-Host "Current namespace: $Namespace"
}

function setns {
    param(
        [string]$Namespace
    )

    k config set-context --current --namespace=$Namespace
}
