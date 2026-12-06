# .SYNOPSIS
# Discovers or reads the owned Pester file inventory for one CI job.
#
# .DESCRIPTION
# Discover walks the configured test root once and writes a versioned inventory
# when it selects a test. Read validates the inventory and returns literal
# FileInfo objects without enumerating the test tree again.
#
# .PARAMETER Mode
# Discover creates the inventory. Read validates an existing inventory.
#
# .PARAMETER CheckoutRoot
# Absolute path to the CI job's trusted repository checkout.
#
# .PARAMETER TestRoot
# Repository-relative path of the ordinary directory that owns the tests.
#
# .PARAMETER InventoryPath
# Absolute path of the inventory within the job's private temporary directory.
#
# .EXAMPLE
# & $inventoryScript -Mode Discover -CheckoutRoot $checkout -TestRoot 'tests/' -InventoryPath $inventory
# Returns zero when a valid root is absent or contains no eligible tests.
#
# .EXAMPLE
# & $inventoryScript -Mode Read -CheckoutRoot $checkout -TestRoot 'tests/' -InventoryPath $inventory
# Returns the validated files selected by Discover for this root.
#
# .INPUTS
# None.
#
# .OUTPUTS
# System.Int32 in Discover mode. Zero means skip, and positive values count
# selected files. System.IO.FileInfo in Read mode, one per selected file.
#
# .NOTES
# Version: 1.0.20261206.0
# Positional parameters are not supported.
[CmdletBinding(PositionalBinding = $false)]
[OutputType([int], [System.IO.FileInfo])]
param(
    [Parameter(Mandatory)]
    [ValidateSet('Discover', 'Read')]
    [string]$Mode,

    [Parameter(Mandatory)]
    [string]$CheckoutRoot,

    [Parameter(Mandatory)]
    [string]$TestRoot,

    [Parameter(Mandatory)]
    [string]$InventoryPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$boolWindows = [System.IO.Path]::DirectorySeparatorChar -eq '\'
$objNameComparer = if ($boolWindows) {
    [System.StringComparer]::OrdinalIgnoreCase
} else {
    [System.StringComparer]::Ordinal
}
$objExcludedDirectories = [System.Collections.Generic.HashSet[string]]::new($objNameComparer)
$objExcludedDirectories.UnionWith([string[]]@('node_modules', '.git', '.svn', '.hg'))
$objReparsePoint = [System.IO.FileAttributes]::ReparsePoint
$objUtf8 = [System.Text.UTF8Encoding]::new($false, $true)

function Split-PesterInventoryRelativePath {
    # .SYNOPSIS
    # Splits a portable inventory path into validated literal components.
    #
    # .DESCRIPTION
    # Accepts slash-separated names. Rejects ambiguous components before
    # filesystem access, including a suffix below an absent root component.
    #
    # .PARAMETER RelativePath
    # The normalized relative path to validate.
    #
    # .EXAMPLE
    # Split-PesterInventoryRelativePath -RelativePath 'unit/One.Tests.ps1'
    # Returns the directory and file names separately.
    #
    # .EXAMPLE
    # Split-PesterInventoryRelativePath -RelativePath 'unit/../Two.Tests.ps1'
    # Throws because the second component is a parent reference.
    #
    # .INPUTS
    # None.
    #
    # .OUTPUTS
    # System.String for each validated component.
    #
    # .NOTES
    # Private helper. Version: 1.0.20261206.0
    # Positional parameters are not supported.
    [CmdletBinding(PositionalBinding = $false)]
    [OutputType([string])]
    param(
        [AllowEmptyString()]
        [string]$RelativePath
    )

    $arrInvalidCharacters = [System.IO.Path]::GetInvalidFileNameChars()
    foreach ($strComponent in $RelativePath.Split('/')) {
        if ([string]::IsNullOrWhiteSpace($strComponent) -or $strComponent -in @('.', '..') -or
            $strComponent.Contains('\') -or $strComponent.IndexOfAny($arrInvalidCharacters) -ge 0) {
            throw 'The Pester inventory path contains an invalid component.'
        }
        if ($boolWindows) {
            if ($strComponent.Length -gt 255 -or $strComponent -match '[ .]$' -or
                $strComponent -match '^(CON|PRN|AUX|NUL|COM[1-9\u00B9\u00B2\u00B3]|LPT[1-9\u00B9\u00B2\u00B3]) *(?:\.|$)') {
                throw 'The Pester inventory path contains an invalid Windows name.'
            }
        } elseif ($objUtf8.GetByteCount($strComponent) -gt 255) {
            throw 'The Pester inventory path contains an overlong component.'
        }
        $strComponent
    }
}

function Get-PesterInventoryEntry {
    # .SYNOPSIS
    # Gets one ordinary filesystem entry without following a linked leaf.
    #
    # .DESCRIPTION
    # Returns no item only for an explicitly allowed missing entry. Errors
    # from an unreadable path and unexpected entry types terminate the job.
    #
    # .PARAMETER LiteralPath
    # Absolute filesystem path whose containing directories were validated.
    #
    # .PARAMETER AllowMissing
    # Return no item when the entry is confirmed absent.
    #
    # .PARAMETER ExpectedName
    # Verify the filesystem's stored spelling of a child name.
    #
    # .EXAMPLE
    # Get-PesterInventoryEntry -LiteralPath $testDirectory
    # Returns the directory when it is ordinary and present.
    #
    # .EXAMPLE
    # Get-PesterInventoryEntry -LiteralPath $testDirectory -AllowMissing
    # Emits nothing when the directory is confirmed absent.
    #
    # .INPUTS
    # None.
    #
    # .OUTPUTS
    # System.IO.FileSystemInfo for an ordinary entry.
    #
    # .NOTES
    # Private helper. Version: 1.0.20261206.0
    # Positional parameters are not supported.
    [CmdletBinding(PositionalBinding = $false)]
    [OutputType([System.IO.FileSystemInfo])]
    param(
        [Parameter(Mandatory)]
        [string]$LiteralPath,

        [switch]$AllowMissing,

        [string]$ExpectedName
    )

    try {
        $objAttributes = [System.IO.File]::GetAttributes($LiteralPath)
    } catch [System.IO.FileNotFoundException], [System.IO.DirectoryNotFoundException] {
        if ($AllowMissing) {
            return
        }
        throw
    }
    if ($objAttributes -band $objReparsePoint) {
        throw 'Linked entries are unsupported in the owned Pester inventory.'
    }
    if ($ExpectedName) {
        # A literal lookup can echo the requested casing on insensitive
        # volumes. Query the named entry to verify its stored spelling.
        $strParent = [System.IO.Path]::GetDirectoryName($LiteralPath)
        $hashtableLookup = @{ LiteralPath = $strParent; Force = $true; ErrorAction = 'Stop' }
        if ($ExpectedName.IndexOfAny([char[]]'*?"<>') -lt 0) {
            $hashtableLookup.Filter = $ExpectedName
        }
        $arrEntries = @(
            Get-ChildItem @hashtableLookup |
                Where-Object { $objNameComparer.Equals($_.Name, $ExpectedName) }
        )
        if ($arrEntries.Count -ne 1) {
            throw 'An owned Pester path does not match an ordinary stored name.'
        }
        $objEntry = $arrEntries[0]
    } else {
        $objEntry = Get-Item -LiteralPath $LiteralPath -Force -ErrorAction Stop
    }
    if ($objEntry.Attributes -band $objReparsePoint) {
        throw 'Linked entries are unsupported in the owned Pester inventory.'
    }
    return $objEntry
}

if (-not [System.IO.Path]::IsPathRooted($CheckoutRoot) -or
    -not [System.IO.Path]::IsPathRooted($InventoryPath)) {
    throw 'The checkout and inventory paths must be absolute.'
}
$strCheckoutPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($CheckoutRoot)
$strInventoryPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($InventoryPath)
$strNormalizedRoot = if ($boolWindows) { $TestRoot.Replace('\', '/') } else { $TestRoot }
if ($strNormalizedRoot.EndsWith('/')) {
    $strNormalizedRoot = $strNormalizedRoot.Substring(0, $strNormalizedRoot.Length - 1)
}
$arrRootComponents = @(Split-PesterInventoryRelativePath -RelativePath $strNormalizedRoot)
foreach ($strComponent in $arrRootComponents) {
    if ($objExcludedDirectories.Contains($strComponent)) {
        throw 'The configured Pester root enters an excluded directory.'
    }
}

$objTestDirectory = Get-PesterInventoryEntry -LiteralPath $strCheckoutPath
if ($objTestDirectory -isnot [System.IO.DirectoryInfo]) {
    throw 'The Pester checkout must be an ordinary directory.'
}
foreach ($strComponent in $arrRootComponents) {
    $strPath = [System.IO.Path]::Combine($objTestDirectory.FullName, $strComponent)
    $objTestDirectory = Get-PesterInventoryEntry -LiteralPath $strPath -ExpectedName $strComponent -AllowMissing:($Mode -eq 'Discover')
    if ($null -eq $objTestDirectory) {
        return 0
    }
    if ($objTestDirectory -isnot [System.IO.DirectoryInfo]) {
        throw 'The configured Pester root is not an ordinary directory.'
    }
}

if ($Mode -eq 'Discover') {
    $objDirectories = [System.Collections.Generic.Stack[System.IO.DirectoryInfo]]::new()
    $objDirectories.Push($objTestDirectory)
    $strRootPrefix = $objTestDirectory.FullName + [System.IO.Path]::DirectorySeparatorChar
    $listFilePaths = [System.Collections.Generic.List[string]]::new()
    while ($objDirectories.Count -gt 0) {
        $objDirectory = $objDirectories.Pop()
        foreach ($objEntry in (Get-ChildItem -LiteralPath $objDirectory.FullName -Force -ErrorAction Stop)) {
            if ($objEntry.Attributes -band $objReparsePoint) {
                throw 'Linked entries are unsupported in the owned Pester inventory.'
            }
            if ($objEntry -is [System.IO.DirectoryInfo]) {
                if (-not $objExcludedDirectories.Contains($objEntry.Name)) {
                    $objDirectories.Push($objEntry)
                }
                continue
            }
            if ($objEntry -isnot [System.IO.FileInfo] -or
                (-not $boolWindows -and [string]$objEntry.UnixStat.ItemType -cne 'File')) {
                throw 'An entry in the owned Pester tree is not an ordinary file or directory.'
            }
            if ($objEntry.Name.EndsWith('.Tests.ps1', [System.StringComparison]::Ordinal)) {
                $strRelativePath = $objEntry.FullName.Substring($strRootPrefix.Length)
                if ($boolWindows) {
                    $strRelativePath = $strRelativePath.Replace('\', '/')
                }
                $null = Split-PesterInventoryRelativePath -RelativePath $strRelativePath
                [System.IO.File]::OpenRead($objEntry.FullName).Dispose()
                $listFilePaths.Add($strRelativePath)
            }
        }
    }
    if ($listFilePaths.Count -eq 0) {
        return 0
    }

    $listFilePaths.Sort([System.StringComparer]::Ordinal)
    $hashtableInventory = [ordered]@{
        version = 1
        root = $strNormalizedRoot
        files = $listFilePaths.ToArray()
    }
    $strJson = ConvertTo-Json -InputObject $hashtableInventory -Compress
    $objStream = [System.IO.File]::Open($strInventoryPath, [System.IO.FileMode]::CreateNew)
    try {
        $arrBytes = $objUtf8.GetBytes($strJson)
        $objStream.Write($arrBytes, 0, $arrBytes.Length)
    } finally {
        $objStream.Dispose()
    }
    return $listFilePaths.Count
}

$objInventoryFile = Get-PesterInventoryEntry -LiteralPath $strInventoryPath
if ($objInventoryFile -isnot [System.IO.FileInfo] -or
    (-not $boolWindows -and [string]$objInventoryFile.UnixStat.ItemType -cne 'File')) {
    throw 'The Pester inventory must be an ordinary file.'
}
$strJson = $objUtf8.GetString([System.IO.File]::ReadAllBytes($strInventoryPath))
$objInventory = ConvertFrom-Json -InputObject $strJson -ErrorAction Stop
if ($objInventory -isnot [pscustomobject] -or
    @($objInventory.PSObject.Properties.Name).Count -ne 3 -or
    ($objInventory.version -isnot [int] -and $objInventory.version -isnot [long]) -or
    $objInventory.version -ne 1 -or
    $objInventory.root -isnot [string] -or $objInventory.root -cne $strNormalizedRoot -or
    $objInventory.files -isnot [Array] -or $objInventory.files.Count -eq 0) {
    throw 'The Pester inventory format or test root is invalid.'
}

$objSeenPaths = [System.Collections.Generic.HashSet[string]]::new($objNameComparer)
$listTestFiles = [System.Collections.Generic.List[System.IO.FileInfo]]::new()
foreach ($objPath in $objInventory.files) {
    if ($objPath -isnot [string] -or -not $objSeenPaths.Add($objPath)) {
        throw 'The Pester inventory contains an invalid or duplicate path.'
    }
    $arrComponents = @(Split-PesterInventoryRelativePath -RelativePath $objPath)
    $strPath = $objTestDirectory.FullName
    for ($intIndex = 0; $intIndex -lt $arrComponents.Count - 1; $intIndex++) {
        $strComponent = $arrComponents[$intIndex]
        if ($objExcludedDirectories.Contains($strComponent)) {
            throw 'An inventory path enters an excluded directory.'
        }
        $strDirectoryPath = [System.IO.Path]::Combine($strPath, $strComponent)
        $objDirectory = Get-PesterInventoryEntry -LiteralPath $strDirectoryPath -ExpectedName $strComponent
        if ($objDirectory -isnot [System.IO.DirectoryInfo]) {
            throw 'An inventory path enters a non-directory.'
        }
        $strPath = $objDirectory.FullName
    }
    $strName = $arrComponents[-1]
    $strFilePath = [System.IO.Path]::Combine($strPath, $strName)
    $objFile = Get-PesterInventoryEntry -LiteralPath $strFilePath -ExpectedName $strName
    if (-not $strName.EndsWith('.Tests.ps1', [System.StringComparison]::Ordinal) -or
        $objFile -isnot [System.IO.FileInfo] -or
        -not $objFile.Name.EndsWith('.Tests.ps1', [System.StringComparison]::Ordinal) -or
        (-not $boolWindows -and [string]$objFile.UnixStat.ItemType -cne 'File')) {
        throw 'An inventory path does not identify an ordinary Pester test file.'
    }
    [System.IO.File]::OpenRead($objFile.FullName).Dispose()
    $listTestFiles.Add($objFile)
}
$listTestFiles
