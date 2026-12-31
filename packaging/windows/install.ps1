# Orapheo installer for Windows 10/11 (x64), for beta testers.
# Started by « Installer.cmd » (double click) from the extracted archive; can be run again to
# update: the settings are kept. Written in UTF-8 with a byte order mark (Windows PowerShell 5.1
# reads a file without it in the ANSI code page) and CRLF line ends: scripts/make_beta.py takes care.
#Requires -Version 5.1

$ErrorActionPreference = 'Stop'
$Src = Join-Path $PSScriptRoot 'orapheo'
$VcRedistUrl = 'https://aka.ms/vs/17/release/vc_redist.x64.exe'
$VcMin = [version]'14.40'

function Step([string]$m) { Write-Host ''; Write-Host "==> $m" -ForegroundColor Cyan }
function Info([string]$m) { Write-Host "    $m" }
function Warn([string]$m) { Write-Host "    ! $m" -ForegroundColor Yellow }
function Ask([string]$q) {
    $r = Read-Host "    $q [O/n]"
    return ($r -eq '' -or $r -match '^[OoYy]')
}
function Fail([string]$m) {
    Write-Host ''
    Write-Host "    $m" -ForegroundColor Red
    Write-Host '    Installation interrompue.' -ForegroundColor Red
    exit 1
}

if (Test-Path (Join-Path $PSScriptRoot 'VERSION.txt')) {
    Write-Host ('Orapheo ' + (Get-Content (Join-Path $PSScriptRoot 'VERSION.txt') -Raw).Trim())
}
if (-not (Test-Path (Join-Path $Src 'pyproject.toml'))) {
    Fail "Dossier « orapheo » introuvable à côté de ce script : extraire toute l'archive (clic droit > Extraire tout…), puis lancer Installer.cmd depuis le dossier extrait."
}

# --- 1. This computer -----------------------------------------------------------------------
Step 'Vérification de cet ordinateur'
if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64' -and $env:PROCESSOR_ARCHITEW6432 -ne 'AMD64') {
    Fail "Processeur non pris en charge ($env:PROCESSOR_ARCHITECTURE) : il faut un Windows 64 bits sur processeur Intel ou AMD (pas ARM)."
}
$build = [Environment]::OSVersion.Version.Build
if ($build -lt 22000) {
    Warn "Windows 10 (version $build) : l'assistant a été essayé sous Windows 11 seulement."
} else {
    Info "Windows 11 (version $build)"
}
$identity = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if ($identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Warn "Ce script tourne avec les droits d'administrateur : l'assistant sera installé pour le compte $env:USERNAME."
    Warn "Si ce n'est pas votre compte habituel, fermer cette fenêtre et relancer Installer.cmd par un double clic, sans « Exécuter en tant qu'administrateur »."
    if (-not (Ask 'Continuer quand même ?')) { exit 1 }
}

# --- 2. Visual C++ runtime (onnxruntime, used to hear speech, crashes with an older one) ------
Step 'Runtime Visual C++ de Microsoft (2015-2022)'
function VcVersion {
    $dll = Join-Path $env:SystemRoot 'System32\msvcp140.dll'
    if (-not (Test-Path $dll)) { return $null }
    $v = (Get-Item $dll).VersionInfo
    return [version]::new($v.FileMajorPart, $v.FileMinorPart, $v.FileBuildPart, $v.FilePrivatePart)
}
$vc = VcVersion
if ($vc -and $vc -ge $VcMin) {
    Info "version $vc : bon"
} else {
    if ($vc) { Info "version $vc : trop ancienne (il faut $VcMin ou plus)" } else { Info 'absent' }
    Info "Téléchargement officiel de Microsoft : $VcRedistUrl"
    if (-not (Ask "Le télécharger et l'installer maintenant (Windows demandera l'autorisation) ?")) {
        Fail "Le runtime Visual C++ est nécessaire. L'installer depuis l'adresse ci-dessus, puis relancer Installer.cmd."
    }
    $exe = Join-Path $env:TEMP 'vc_redist.x64.exe'
    $ProgressPreference = 'SilentlyContinue'  # the progress bar slows Invoke-WebRequest down a lot
    Invoke-WebRequest -Uri $VcRedistUrl -OutFile $exe -UseBasicParsing
    $p = Start-Process -FilePath $exe -ArgumentList '/install', '/passive', '/norestart' -Verb RunAs -Wait -PassThru
    Remove-Item $exe -ErrorAction SilentlyContinue
    # 1638: a newer version is already installed; 3010: installed, restart advised
    if ($p.ExitCode -notin 0, 1638, 3010) { Fail "L'installation du runtime Visual C++ a échoué (code $($p.ExitCode))." }
    $vc = VcVersion
    if (-not $vc -or $vc -lt $VcMin) { Fail "Le runtime Visual C++ est toujours trop ancien ($vc)." }
    Info "version $vc installée"
    if ($p.ExitCode -eq 3010) { Warn "Windows conseille de redémarrer l'ordinateur ; possible après la fin de l'installation." }
}

# --- 3. uv (installs Python and the application's packages) ---------------------------------
Step 'uv (gestionnaire Python)'
$localBin = Join-Path $env:USERPROFILE '.local\bin'
if ($env:Path -notlike "*$localBin*") { $env:Path = "$localBin;$env:Path" }
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Info "uv n'est pas installé. Installation officielle (Astral) : https://docs.astral.sh/uv/"
    if (-not (Ask "Installer uv maintenant (dans $localBin) ?")) { Fail 'uv est nécessaire.' }
    powershell -NoProfile -ExecutionPolicy ByPass -Command 'irm https://astral.sh/uv/install.ps1 | iex'
    if ($LASTEXITCODE -ne 0 -or -not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Fail "L'installation de uv a échoué."
    }
}
Info (uv --version)

# --- 4. The application ---------------------------------------------------------------------
Step "Installation d'Orapheo"
# A running assistant holds its program files: stopped first (an update). Found by its command
# line too: the launcher of the tool's environment starts uv's own Python as a child process,
# which outlives the launcher stopped alone.
$toolsDir = (uv tool dir).Trim()
# 'aivoicecontrol': the application's name until December 2026 (AIVoiceControl), replaced here
$running = @(Get-CimInstance Win32_Process | Where-Object {
    $path = $_.ExecutablePath
    ($_.CommandLine -match '\s-m\s+(orapheo|aivoicecontrol)(\s|\.|$)') -or
    ($path -and @('orapheo', 'aivoicecontrol' | Where-Object {
        $path.StartsWith((Join-Path $toolsDir $_) + '\', 'OrdinalIgnoreCase')
    }).Count -gt 0)
})
if ($running.Count -gt 0) {
    Info "Orapheo est en marche (mise à jour)."
    if (-not (Ask "Le quitter pour continuer ?")) { Fail "Quitter Orapheo (icône > Quitter), puis relancer Installer.cmd." }
    $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 1
}
if (Test-Path (Join-Path $toolsDir 'aivoicecontrol')) {
    Info "Ancienne version trouvée (AIVoiceControl) : remplacée par Orapheo, réglages conservés."
    uv tool uninstall aivoicecontrol
}
$oldConfDir = Join-Path $env:APPDATA 'aivoicecontrol'
if ((Test-Path $oldConfDir) -and -not (Test-Path (Join-Path $env:APPDATA 'orapheo'))) {
    Move-Item $oldConfDir (Join-Path $env:APPDATA 'orapheo')
    Info "réglages déplacés dans $(Join-Path $env:APPDATA 'orapheo')"
}
# A NVIDIA card with its driver (nvidia-smi comes with it): transcription on the GPU, with the
# cuBLAS libraries (option cuda, about 600 MB more).
# Its whole output read before taking the first line: « | Select-Object -First 1 » stops
# nvidia-smi as soon as a line comes, and its exit code is then -1 now and then (a card seen
# as missing, installed without the cuda option: seen on a GTX 1050 Ti, 16 December 2026).
$gpu = $null
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    $names = @(& nvidia-smi --query-gpu=name --format=csv,noheader 2>$null)
    if ($LASTEXITCODE -eq 0 -and $names.Count -gt 0 -and $names[0]) { $gpu = "$($names[0])".Trim() }
}
if (-not $gpu) {  # nvidia-smi missing or failing: the cards Windows knows, with their driver
    $gpu = Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match 'NVIDIA' } | Select-Object -ExpandProperty Name -First 1
}
if ($gpu) {
    $extras = 'cuda,tts'
    Info "Carte NVIDIA : $gpu (transcription sur la carte graphique)"
} else {
    $extras = 'tts'
    Warn 'Pas de carte NVIDIA utilisable : la transcription tournera sur le processeur (plus lente).'
}
Info 'Téléchargement de Python et des bibliothèques (1 à 2 Go la première fois) : patienter.'
Push-Location $Src  # « .[tts] »: a path with spaces or brackets would not do as a requirement
try {
    uv tool install --force --managed-python --python 3.12 --constraints constraints.txt ".[$extras]"
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
if ($code -ne 0) { Fail "L'installation a échoué (code $code). Copier ce qui précède pour le signaler." }
$orapheo = Join-Path (uv tool dir --bin).Trim() 'orapheo.exe'
if (-not (Test-Path $orapheo)) { Fail "orapheo.exe introuvable après l'installation ($orapheo)." }

# --- 5. Settings ----------------------------------------------------------------------------
Step 'Réglages'
$confDir = Join-Path $env:APPDATA 'orapheo'
$conf = Join-Path $confDir 'config.toml'
if (Test-Path $conf) {
    Info "réglages existants conservés ($conf)"
} elseif ($gpu) {
    Info 'réglages par défaut (transcription locale avec le modèle large-v3-turbo sur la carte graphique)'
} else {
    New-Item -ItemType Directory -Force -Path $confDir | Out-Null
    # Without a GPU, the « small » model: the default one (large-v3-turbo) is too slow on a processor.
    $text = "# Written by the installer: the transcription model that runs well on a processor.`r`n" +
            "[stt]`r`nmodel = `"small`"`r`n"
    [IO.File]::WriteAllText($conf, $text, [Text.UTF8Encoding]::new($false))  # TOML: no byte order mark
    Info "réglages de départ écrits ($conf) : transcription locale avec le modèle « small »"
}

# --- 6. Start menu, autostart and checks ----------------------------------------------------
Step 'Menu Démarrer, démarrage avec Windows, vérification'
& $orapheo setup
if ($LASTEXITCODE -ne 0) { Warn "« orapheo setup » signale un problème (voir ci-dessus)." }

Step 'Terminé'
Info "Orapheo est dans le menu Démarrer et démarrera avec Windows."
Info "Au premier lancement, un guide parlé s'ouvre ; les modèles se téléchargent pendant ce temps (1 à 2 Go)."
Info "Ensuite : icône près de l'horloge > Configuration… > onglet « Commandes vocales » : saisir votre clé OpenRouter."
Info "Voir LISEZMOI.txt pour la suite."
if (Ask 'Lancer Orapheo maintenant ?') {
    $lnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'Orapheo.lnk'
    if (Test-Path $lnk) { Start-Process $lnk } else { Start-Process $orapheo -ArgumentList 'tray' -WindowStyle Hidden }
}
