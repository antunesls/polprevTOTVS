$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$venv = Join-Path $ProjectRoot ".venv"
$venvPython = Join-Path $venv "Scripts\python.exe"
$versionCheck = "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"

function Test-PythonCommand {
    # Roda o interpretador de verdade, com a entrada fechada e limite de tempo: o atalho da
    # Microsoft Store (WindowsApps\python.exe) existe no PATH mas nao executa codigo, o py.exe
    # pode parar esperando resposta no console, e versoes antigas sao recusadas.
    param([string[]]$Command)
    try {
        $exe, $rest = $Command
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $exe
        $psi.Arguments = ((@($rest) + @("-c", "`"$versionCheck`"")) | Where-Object { $_ }) -join " "
        $psi.UseShellExecute = $false
        $psi.RedirectStandardInput = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $process = [System.Diagnostics.Process]::Start($psi)
        $process.StandardInput.Close()
        if (-not $process.WaitForExit(15000)) {
            $process.Kill()
            return $false
        }
        return $process.ExitCode -eq 0
    } catch {
        return $false
    }
}

function Find-BasePython {
    # Caminhos completos: chamar "python" pelo nome pega sempre o primeiro do PATH (o atalho da Store).
    $candidates = @()
    foreach ($name in @("python", "python3")) {
        foreach ($cmd in @(Get-Command $name -All -CommandType Application -ErrorAction SilentlyContinue)) {
            if ($cmd.Source -notlike "*\WindowsApps\*") {
                $candidates += ,@($cmd.Source)
            }
        }
    }
    $py = Get-Command py -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($py) {
        $candidates += ,@($py.Source, "-3")
    }
    foreach ($candidate in $candidates) {
        if (Test-PythonCommand $candidate) {
            return ,$candidate
        }
    }
    return $null
}

if ((Test-Path $venvPython) -and -not (Test-PythonCommand @($venvPython))) {
    Write-Host "[VENV] Ambiente virtual com Python antigo ou quebrado; recriando..."
    Remove-Item -Recurse -Force $venv
}

if (-not (Test-Path $venvPython)) {
    $basePython = Find-BasePython
    if (-not $basePython) {
        Write-Error "Python 3.10+ nao encontrado. Instale o Python 3.10+ (python.org ou 'winget install Python.Python.3.13') e abra um novo terminal."
        exit 1
    }
    Write-Host "[VENV] Criando ambiente virtual..."
    $exe, $rest = $basePython
    & $exe @rest -m venv $venv
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Falha ao criar ambiente virtual."
        exit 1
    }
}

if (Test-Path (Join-Path $ProjectRoot "requirements.txt")) {
    Write-Host "[DEPENDENCIAS] Instalando pacotes..."
    & $venvPython -m pip install -r "$ProjectRoot\requirements.txt" --quiet --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Falha ao instalar dependencias."
        exit 1
    }
}

Set-Location -LiteralPath $ProjectRoot
& $venvPython run.py @args
exit $LASTEXITCODE
