param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Update', 'Release', 'Version')]
    [string]$Action
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$repository = 'x-JKs/D1LFG'
$tokenWasEntered = $false
$authVerified = $false
$publishFiles = @(
    '.gitignore',
    '.gitattributes',
    'README.md',
    'Update-GitHub.bat',
    'Create-Release.bat',
    'requirements.txt',
    'desktop.py',
    'xbox_auth.py',
    'rta.py',
    'index.html',
    'icon.ico',
    'icon.png',
    'assets/logo.png',
    'scripts/publish.ps1'
)
Set-Location -LiteralPath $repo

function Run([string]$program, [string[]]$arguments) {
    & $program @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$program failed with exit code $LASTEXITCODE."
    }
}

function GitValue([string[]]$arguments) {
    $value = & git @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Could not read Git state: git $($arguments -join ' ')"
    }
    return ($value | Out-String).Trim()
}

function Check-Repository {
    foreach ($program in @('git', 'gh')) {
        if (-not (Get-Command $program -ErrorAction SilentlyContinue)) {
            throw "Install $program and try again."
        }
    }
    $gitRoot = (GitValue @('rev-parse', '--show-toplevel')).Replace('/', '\')
    if ($gitRoot -ne $repo) {
        throw "Run this script from the D1 LFG source folder that is connected to Git."
    }
    $remote = GitValue @('remote', 'get-url', 'origin')
    if ($remote -notmatch '^https://github\.com/x-JKs/D1LFG(?:\.git)?$') {
        throw "Git origin points to $remote, not $repository."
    }
    if ((GitValue @('branch', '--show-current')) -ne 'main') {
        throw 'Switch to the main branch before publishing.'
    }
    $tracked = @(& git ls-files)
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not inspect tracked files.'
    }
    $unexpected = @($tracked | Where-Object { $_ -notin $publishFiles })
    if ($unexpected.Count) {
        throw "Unexpected tracked file(s): $($unexpected -join ', '). Remove these from Git before publishing."
    }
}

function Check-Remote {
    Run git @('fetch', 'origin', 'main')
    & git merge-base --is-ancestor origin/main HEAD
    if ($LASTEXITCODE -ne 0) {
        throw 'GitHub has newer changes. Pull and review them before publishing; this script will not overwrite them.'
    }
}

function Ensure-Identity {
    $name = (& git config user.name | Out-String).Trim()
    $email = (& git config user.email | Out-String).Trim()
    if ($name -and $email) {
        return
    }
    Ensure-GitHubAuth
    $profileText = & gh api user --jq '{login: .login, id: .id}'
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not read your GitHub account for commit attribution.'
    }
    $profile = ($profileText | Out-String).Trim() | ConvertFrom-Json
    if (-not $profile.login -or -not $profile.id) {
        throw 'GitHub did not return an account name and ID.'
    }
    if (-not $name) {
        Run git @('config', '--local', 'user.name', [string]$profile.login)
    }
    if (-not $email) {
        $privateEmail = "$($profile.id)+$($profile.login)@users.noreply.github.com"
        Run git @('config', '--local', 'user.email', $privateEmail)
    }
}

function Ensure-GitHubAuth {
    if ($script:authVerified) {
        return
    }
    if (-not $env:GH_TOKEN) {
        Write-Host 'Enter a GitHub key for D1LFG with Contents: Read and write.'
        Write-Host 'This is not your Bungie API key. It will not be shown or saved.'
        $secure = Read-Host 'GitHub token' -AsSecureString
        if ($secure.Length -eq 0) {
            throw 'A GitHub token is required.'
        }
        $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try {
            $env:GH_TOKEN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
            $script:tokenWasEntered = $true
        } finally {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        }
    }
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $account = & gh api user --jq .login 2>$null
        $authExitCode = $LASTEXITCODE
        $canPush = & gh api "repos/$repository" --jq .permissions.push 2>$null
        $permissionExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($authExitCode -ne 0 -or -not $account) {
        throw 'GitHub rejected this key. Check that it is a GitHub token with access to D1LFG.'
    }
    if ($permissionExitCode -ne 0 -or [string]$canPush -ne 'true') {
        throw 'This key cannot write to D1LFG. In GitHub token settings, select the D1LFG repository and set Contents to Read and write.'
    }
    $script:authVerified = $true
    Write-Host "GitHub key accepted for $account."
}

function Update-Code([string]$commitMessage = '') {
    Check-Remote
    Run git (@('add', '--') + $publishFiles)
    & git diff --cached --quiet
    if ($LASTEXITCODE -eq 1) {
        Write-Host 'Changes ready to publish:'
        Run git @('diff', '--cached', '--stat')
        Ensure-Identity
        $message = $commitMessage.Trim()
        if (-not $message) {
            $message = (Read-Host 'Describe what changed for this commit').Trim()
        }
        if (-not $message) {
            throw 'No commit message entered. Nothing was published.'
        }
        Run git @('commit', '-m', $message)
    } elseif ($LASTEXITCODE -ne 0) {
        throw 'Could not inspect staged changes.'
    }
    $head = GitValue @('rev-parse', 'HEAD')
    $remoteHead = GitValue @('rev-parse', 'origin/main')
    if ($head -eq $remoteHead) {
        Write-Host 'GitHub is already up to date.'
        return
    }
    Ensure-GitHubAuth
    Run git @('-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential', 'push', 'origin', 'main')
    Write-Host "Code updated: https://github.com/$repository"
}

function Next-ReleaseVersion {
    $tags = @(& git ls-remote --tags --refs origin 'refs/tags/v*')
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not check versions on GitHub.'
    }
    $best = @(-1, -1, -1)
    foreach ($tag in $tags) {
        if ($tag -notmatch 'refs/tags/v(\d+)\.(\d+)\.(\d+)$') {
            continue
        }
        $parts = @([int]$Matches[1], [int]$Matches[2], [int]$Matches[3])
        if ($parts[0] -gt $best[0] -or
            ($parts[0] -eq $best[0] -and $parts[1] -gt $best[1]) -or
            ($parts[0] -eq $best[0] -and $parts[1] -eq $best[1] -and $parts[2] -gt $best[2])) {
            $best = $parts
        }
    }
    if ($best[0] -lt 0) {
        return 'v1.0.0'
    }
    return "v$($best[0]).$($best[1]).$($best[2] + 1)"
}

function Make-Release {
    $notes = (Read-Host 'What changed? This is also the commit message if files changed').Trim()
    if (-not $notes) {
        throw 'A description of the changes is required.'
    }
    Update-Code $notes
    if (@(& git status --porcelain).Count -gt 0) {
        throw 'Some file changes remain unpublished. Review them before releasing.'
    }
    $head = GitValue @('rev-parse', 'HEAD')
    if ($head -ne (GitValue @('rev-parse', 'origin/main'))) {
        throw 'The latest commit is not on GitHub yet. Run Update-GitHub.bat first.'
    }
    $dist = Join-Path $repo 'dist'
    $build = Join-Path $repo 'build'
    $pendingFile = Join-Path $dist 'pending-release.json'
    $resuming = $false
    New-Item -ItemType Directory -Path $dist -Force | Out-Null

    if (Test-Path -LiteralPath $pendingFile) {
        $pending = Get-Content -LiteralPath $pendingFile -Raw | ConvertFrom-Json
        if ($pending.commit -ne $head) {
            throw 'An unfinished draft belongs to an earlier commit. Finish or remove that draft before releasing new code.'
        }
        $version = [string]$pending.version
        $draft = & gh release view $version --repo $repository --json isDraft --jq .isDraft
        if ($LASTEXITCODE -ne 0) {
            throw "Could not inspect the unfinished $version release."
        }
        if ([string]$draft -eq 'true') {
            $resuming = $true
            Write-Host "Resuming draft $version"
        } else {
            Remove-Item -LiteralPath $pendingFile -Force
        }
    }

    if (-not $resuming) {
        $version = Next-ReleaseVersion
    }

    Write-Host "Publishing $version"
    $notesFile = Join-Path $dist "release-notes-$version.txt"
    [System.IO.File]::WriteAllText($notesFile, $notes, [System.Text.UTF8Encoding]::new($false))

    if (-not $resuming) {
        Write-Host 'Checking whether GitHub allows this key to create a release...'
        try {
            Run gh @(
                'release', 'create', $version, '--draft', '--repo', $repository,
                '--target', $head, '--title', "D1 LFG $version",
                '--notes-file', $notesFile
            )
        } catch {
            throw 'GitHub refused to create a release. Check that your token belongs to an account with access to D1LFG and grants Contents: Read and write. No build was started.'
        }
        $pending = @{ commit = $head; version = $version } | ConvertTo-Json -Compress
        [System.IO.File]::WriteAllText($pendingFile, $pending, [System.Text.UTF8Encoding]::new($false))
    }

    $zip = Join-Path $dist "D1LFG-$version-Windows-Portable.zip"
    if ($resuming -and (Test-Path -LiteralPath $zip)) {
        Write-Host "Reusing the ZIP already built for $version"
    } else {
        if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
            throw 'Install Python 3.11 to build the portable EXE.'
        }
        Run py @('-3.11', '-m', 'pip', 'install', '-r', 'requirements.txt')
        Run py @(
            '-3.11', '-m', 'PyInstaller', '--noconfirm', '--clean', '--windowed',
            '--onefile', '--name', 'DestinyXboxLFG-Portable',
            '--icon', (Join-Path $repo 'icon.ico'),
            '--add-data', "$(Join-Path $repo 'index.html');.",
            '--distpath', $dist, '--workpath', $build, '--specpath', $build,
            (Join-Path $repo 'desktop.py')
        )
        $exe = Join-Path $dist 'DestinyXboxLFG-Portable.exe'
        if (-not (Test-Path -LiteralPath $exe)) {
            throw 'The portable EXE was not built.'
        }
        if (Test-Path -LiteralPath $zip) {
            Remove-Item -LiteralPath $zip -Force
        }
        Add-Type -AssemblyName System.IO.Compression
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $archive = [System.IO.Compression.ZipFile]::Open($zip, [System.IO.Compression.ZipArchiveMode]::Create)
        try {
            $null = [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $archive, $exe, 'DestinyXboxLFG-Portable.exe',
                [System.IO.Compression.CompressionLevel]::Optimal
            )
            $null = $archive.CreateEntry('settings/')
        } finally {
            $archive.Dispose()
        }
    }

    Write-Host "Uploading $zip"
    try {
        Run gh @('release', 'upload', $version, $zip, '--repo', $repository, '--clobber')
        Run gh @('release', 'edit', $version, '--repo', $repository, '--notes-file', $notesFile, '--draft=false')
    } catch {
        throw "The draft is still on GitHub and the ZIP remains at $zip. Run this batch file again to retry the upload."
    }
    Remove-Item -LiteralPath $pendingFile -Force
    Write-Host "Release published: https://github.com/$repository/releases/tag/$version"
}

try {
    Check-Repository
    if ($Action -eq 'Update') {
        Ensure-GitHubAuth
        Update-Code
    } elseif ($Action -eq 'Version') {
        Write-Host (Next-ReleaseVersion)
    } else {
        Ensure-GitHubAuth
        Make-Release
    }
    exit 0
} catch {
    Write-Host "Error: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
} finally {
    if ($tokenWasEntered) {
        Remove-Item Env:GH_TOKEN -ErrorAction SilentlyContinue
    }
}
