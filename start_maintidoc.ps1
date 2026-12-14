# MaintiDoc - demarrage complet (Docker Desktop + Qdrant + backend + frontend + MLflow facultatif).
# Usage : double-cliquer start_maintidoc.bat, ou dans PowerShell :
#   powershell -ExecutionPolicy Bypass -File .\start_maintidoc.ps1
# Ne supprime rien : aucun "down -v", les volumes (documents, comptes, tickets, vecteurs) sont conserves.

$ErrorActionPreference = 'Stop'
Set-Location -Path $PSScriptRoot
$url = 'http://127.0.0.1:8501'

function Test-Docker {
    docker info --format '{{.ServerVersion}}' 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

# 1. Docker Desktop
if (-not (Test-Docker)) {
    Write-Host '[1/4] Demarrage de Docker Desktop...'
    $exe = 'C:\Program Files\Docker\Docker\Docker Desktop.exe'
    if (-not (Test-Path $exe)) { Write-Host "Docker Desktop introuvable : $exe" -ForegroundColor Red; exit 1 }
    Start-Process -FilePath $exe
    $deadline = (Get-Date).AddMinutes(3)
    while (-not (Test-Docker)) {
        if ((Get-Date) -gt $deadline) { Write-Host 'Docker ne repond pas apres 3 minutes.' -ForegroundColor Red; exit 1 }
        Start-Sleep -Seconds 5
    }
}
Write-Host '[1/4] Docker pret.' -ForegroundColor Green

# 2. Services (qdrant, backend, frontend) ; images deja construites, rien n'est reconstruit
Write-Host '[2/4] Demarrage de qdrant, backend et frontend...'
docker compose up -d qdrant backend frontend
if ($LASTEXITCODE -ne 0) { Write-Host 'Echec de docker compose up.' -ForegroundColor Red; exit 1 }

# 3. Attente de l'etat "healthy"
Write-Host '[3/4] Attente des controles de sante (jusqu a 5 minutes)...'
$deadline = (Get-Date).AddMinutes(5)
do {
    $states = @{}
    foreach ($svc in 'qdrant', 'backend', 'frontend') {
        $id = docker compose ps -q $svc
        $states[$svc] = if ($id) { docker inspect --format '{{.State.Health.Status}}' $id } else { 'absent' }
    }
    $ready = ($states.Values | Where-Object { $_ -ne 'healthy' }).Count -eq 0
    if (-not $ready) {
        if ((Get-Date) -gt $deadline) {
            Write-Host 'Services pas prets :' -ForegroundColor Red
            $states.GetEnumerator() | ForEach-Object { Write-Host "  $($_.Key) : $($_.Value)" }
            Write-Host 'Journal : docker compose logs --tail 50 backend'
            exit 1
        }
        Start-Sleep -Seconds 5
    }
} while (-not $ready)
Write-Host '[3/4] qdrant, backend, frontend : healthy.' -ForegroundColor Green

# 3b. MLflow (facultatif, profil tracking) : un echec ici n'empeche PAS l'application de demarrer.
Write-Host '[3b] Demarrage de MLflow (facultatif)...'
docker compose --profile tracking up -d --no-deps mlflow
if ($LASTEXITCODE -eq 0) {
    Write-Host '[3b] MLflow demarre : http://127.0.0.1:5000 (cliquer "Model training" pour voir les runs).' -ForegroundColor Green
} else {
    Write-Host '[3b] MLflow n a pas demarre ; MaintiDoc fonctionne quand meme.' -ForegroundColor Yellow
}

# 4. Ouverture de l'application
Write-Host "[4/4] Ouverture de $url"
Start-Process $url
Write-Host ''
Write-Host 'MaintiDoc est demarre.' -ForegroundColor Green
Write-Host 'Note : juste apres un redemarrage du backend, la liste des documents peut mettre 15-25 minutes'
Write-Host 'a se preparer (relecture des grands manuels). Connectez-vous UNE fois ; si "Delai depasse" s affiche,'
Write-Host 'ne cliquez plus et ne rafraichissez pas pendant 10 minutes (sinon un manuel peut apparaitre "indisponible").'
Write-Host 'Arreter (sans rien supprimer) : docker compose --profile tracking stop'
