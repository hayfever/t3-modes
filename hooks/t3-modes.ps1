<#
.SYNOPSIS
    Fail-open Windows PowerShell hook wrapper for t3-modes.

.DESCRIPTION
    Reads the provider hook JSON payload from stdin, pipes it to the
    `t3_modes.cli` entry point with `["hook", <Event>]` and PYTHONPATH set to
    this repository's `src` directory, and always exits 0.

    When the event name starts with `agy-` and execution fails, the wrapper
    prints `{}` on stdout so Antigravity never treats the hook as broken.

.EXAMPLE
    Get-Content payload.json | powershell -NoProfile -ExecutionPolicy Bypass -File hooks/t3-modes.ps1 -Event agy-pre-invocation
#>
param(
    [Parameter(Position = 0)]
    [string]$Event = ""
)

$ErrorActionPreference = "Stop"
$script:Utf8NoBom = [System.Text.UTF8Encoding]::new($false)

function Write-StdoutUtf8 {
    param([string]$Text)
    if (-not $Text) {
        return
    }
    try {
        $bytes = $script:Utf8NoBom.GetBytes($Text)
        $stream = [Console]::OpenStandardOutput()
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush()
    } catch {
        try {
            [Console]::Out.Write($Text)
            [Console]::Out.Flush()
        } catch {
            # Nothing else can be done while failing open.
        }
    }
}

function Write-AgyFallback {
    try {
        if ($Event -and $Event.StartsWith("agy-", [System.StringComparison]::OrdinalIgnoreCase)) {
            Write-StdoutUtf8 "{}`n"
        }
    } catch {
        # Nothing else can be done while failing open.
    }
}

function Read-HookStdin {
    $redirected = $false
    try {
        $redirected = [Console]::IsInputRedirected
    } catch {
        $redirected = $true
    }
    if (-not $redirected) {
        return ""
    }
    $reader = [System.IO.StreamReader]::new([Console]::OpenStandardInput(), $script:Utf8NoBom, $true)
    try {
        return $reader.ReadToEnd()
    } finally {
        $reader.Dispose()
    }
}

function Get-PythonCandidates {
    $candidates = @()
    $seen = @{}
    $specs = @(
        @{ Name = "python"; Args = @() },
        @{ Name = "python3"; Args = @() },
        @{ Name = "py"; Args = @("-3") }
    )
    foreach ($spec in $specs) {
        $commands = @(Get-Command $spec.Name -CommandType Application -ErrorAction SilentlyContinue)
        foreach ($command in $commands) {
            if (-not $command.Source) {
                continue
            }
            if ($seen.ContainsKey($command.Source)) {
                continue
            }
            $seen[$command.Source] = $true
            $candidates += @{ Path = $command.Source; Args = $spec.Args }
        }
    }
    return $candidates
}

function Invoke-T3ModesHook {
    param(
        [string]$PythonPath,
        [string[]]$PythonArgs,
        [string]$EventName,
        [string]$InputText
    )

    $argumentList = [System.Collections.Generic.List[string]]::new()
    foreach ($arg in $PythonArgs) {
        $argumentList.Add($arg)
    }
    $argumentList.Add("-c")
    $argumentList.Add("import sys; from t3_modes.cli import main; raise SystemExit(main(sys.argv[1:]))")
    $argumentList.Add("hook")
    $argumentList.Add($EventName)

    $quotedArgs = @()
    foreach ($arg in $argumentList) {
        if ($arg -match '[\s"]') {
            $quotedArgs += '"' + ($arg -replace '"', '\"') + '"'
        } else {
            $quotedArgs += $arg
        }
    }

    $startInfo = [System.Diagnostics.ProcessStartInfo]::new()
    $startInfo.FileName = $PythonPath
    $startInfo.Arguments = ($quotedArgs -join " ")
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardInput = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $startInfo.StandardOutputEncoding = $script:Utf8NoBom
    $startInfo.StandardErrorEncoding = $script:Utf8NoBom

    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $startInfo
    try {
        [void]$process.Start()
        $payload = $script:Utf8NoBom.GetBytes($InputText)
        if ($payload.Length -gt 0) {
            $process.StandardInput.BaseStream.Write($payload, 0, $payload.Length)
        }
        $process.StandardInput.BaseStream.Flush()
        $process.StandardInput.Close()

        $stderrTask = $process.StandardError.ReadToEndAsync()
        $stdout = $process.StandardOutput.ReadToEnd()
        $process.WaitForExit()
        [void]$stderrTask.GetAwaiter().GetResult()

        return [pscustomobject]@{
            ExitCode = $process.ExitCode
            Stdout = $stdout
        }
    } finally {
        $process.Dispose()
    }
}

try {
    if ([string]::IsNullOrWhiteSpace($Event)) {
        exit 0
    }
    if ($Event -notmatch '^[A-Za-z0-9_-]+$') {
        Write-AgyFallback
        exit 0
    }

    $repoRoot = Split-Path -Parent $PSScriptRoot
    $srcDir = Join-Path $repoRoot "src"
    $separator = [System.IO.Path]::PathSeparator
    if ($env:PYTHONPATH) {
        $env:PYTHONPATH = $srcDir + $separator + $env:PYTHONPATH
    } else {
        $env:PYTHONPATH = $srcDir
    }
    $env:PYTHONIOENCODING = "utf-8"

    $inputText = Read-HookStdin
    if (-not $inputText -and $MyInvocation.ExpectingInput) {
        $inputText = (@($input | ForEach-Object { [string]$_ }) -join "`n")
    }
    $candidates = @(Get-PythonCandidates)
    $succeeded = $false

    foreach ($candidate in $candidates) {
        try {
            $result = Invoke-T3ModesHook -PythonPath $candidate.Path -PythonArgs $candidate.Args -EventName $Event -InputText $inputText
            if ($result.ExitCode -ne 0) {
                continue
            }
            if ($result.Stdout) {
                Write-StdoutUtf8 $result.Stdout
            } elseif ($Event.StartsWith("agy-", [System.StringComparison]::OrdinalIgnoreCase)) {
                Write-StdoutUtf8 "{}`n"
            }
            $succeeded = $true
            break
        } catch {
            continue
        }
    }

    if (-not $succeeded) {
        Write-AgyFallback
    }
} catch {
    Write-AgyFallback
}
exit 0
