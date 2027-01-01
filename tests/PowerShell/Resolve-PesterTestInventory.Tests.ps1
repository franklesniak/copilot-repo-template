BeforeAll {
    $strRepositoryRoot = Split-Path -Path (Split-Path -Path $PSScriptRoot -Parent) -Parent
    $script:strInventoryTool = Join-Path -Path $strRepositoryRoot -ChildPath 'src/tools/Resolve-PesterTestInventory.ps1'
    $script:boolWindows = [System.IO.Path]::DirectorySeparatorChar -eq '\'
}

Describe 'Resolve-PesterTestInventory' {
    BeforeEach {
        $script:strFixture = Join-Path -Path $TestDrive -ChildPath ([guid]::NewGuid().ToString())
        $script:strCheckout = Join-Path -Path $script:strFixture -ChildPath 'checkout'
        $script:strTests = Join-Path -Path $script:strCheckout -ChildPath 'tests'
        $null = [System.IO.Directory]::CreateDirectory($script:strTests)
        $script:hashtableInventory = @{
            CheckoutRoot = $script:strCheckout
            TestRoot = 'tests/'
            InventoryPath = Join-Path -Path $script:strFixture -ChildPath 'inventory.json'
        }
    }

    It 'records hidden and ordinary owned tests, then uses the same saved list after a new file is added' {
        $strHidden = Join-Path -Path $script:strTests -ChildPath '.Hidden.Tests.ps1'
        Set-Content -LiteralPath $strHidden -Value '# owned hidden test'
        if ($script:boolWindows) {
            $objHiddenFile = Get-Item -LiteralPath $strHidden
            $objHiddenFile.Attributes = $objHiddenFile.Attributes -bor [System.IO.FileAttributes]::Hidden
        }
        Set-Content -LiteralPath (Join-Path $script:strTests 'Owned.Tests.ps1') -Value '# ordinary owned test'
        Set-Content -LiteralPath (Join-Path $script:strTests 'Other.tests.ps1') -Value '# wrong suffix'
        foreach ($strDirectory in @('node_modules', '.git', '.svn', '.hg', 'node_modules-local', 'Node_Modules')) {
            $strChild = Join-Path $script:strTests $strDirectory
            $null = [System.IO.Directory]::CreateDirectory($strChild)
            Set-Content -LiteralPath (Join-Path $strChild 'Nested.Tests.ps1') -Value '# nested test'
        }
        $strLiteralDirectory = Join-Path $script:strTests '[literal]'
        $null = [System.IO.Directory]::CreateDirectory($strLiteralDirectory)
        Set-Content -LiteralPath (Join-Path $strLiteralDirectory 'Back`tick.Tests.ps1') -Value '# literal path test'

        $boolCaseAlias = Test-Path -LiteralPath (Join-Path $script:strTests 'NODE_MODULES')
        $intExpected = if ($script:boolWindows -or $boolCaseAlias) { 4 } else { 5 }
        if (-not $script:boolWindows) {
            Set-Content -LiteralPath (Join-Path $script:strTests 'Quoted"Name.Tests.ps1') -Value '# literal name test'
            $intExpected++
        }
        & $script:strInventoryTool -Mode Discover @script:hashtableInventory | Should -Be $intExpected
        Set-Content -LiteralPath (Join-Path $script:strTests 'Late.Tests.ps1') -Value '# added after discovery'
        $arrFiles = @(& $script:strInventoryTool -Mode Read @script:hashtableInventory)

        $arrFiles.Count | Should -Be $intExpected
        $arrFiles.Name | Should -Contain '.Hidden.Tests.ps1'
        $arrFiles.Name | Should -Contain 'Owned.Tests.ps1'
        if (-not $script:boolWindows) {
            $arrFiles.Name | Should -Contain 'Quoted"Name.Tests.ps1'
        }
        $arrFiles.Name | Should -Contain 'Back`tick.Tests.ps1'
        $arrFiles.Name | Should -Not -Contain 'Late.Tests.ps1'
        $arrFiles.Name | Should -Not -Contain 'Other.tests.ps1'
        @($arrFiles | Where-Object { $_.Directory.Name -ceq 'node_modules-local' }).Count | Should -Be 1
        @($arrFiles | Where-Object { $_.Directory.Name -cin @('node_modules', '.git', '.svn', '.hg') }).Count |
            Should -Be 0
    }

    It 'returns zero for a confirmed absent or empty root' {
        & $script:strInventoryTool -Mode Discover @script:hashtableInventory | Should -Be 0
        $script:hashtableInventory.TestRoot = 'missing/nested/'
        & $script:strInventoryTool -Mode Discover @script:hashtableInventory | Should -Be 0
        Test-Path -LiteralPath $script:hashtableInventory.InventoryPath | Should -BeFalse
    }

    It 'rejects malformed root paths and a non-directory root' {
        Set-Content -LiteralPath (Join-Path $script:strCheckout 'wrong') -Value 'regular file'
        foreach ($strRoot in @('.', '/tests', 'missing/../tests', 'tests//', 'tests/.git', 'wrong', 'wrong/nested')) {
            $script:hashtableInventory.TestRoot = $strRoot
            { & $script:strInventoryTool -Mode Discover @script:hashtableInventory } | Should -Throw
        }
    }

    It 'rejects a linked directory inside the test root' {
        $strLinkedDirectory = Join-Path $script:strTests 'linked'
        $strTarget = Join-Path $script:strFixture 'target'
        $null = [System.IO.Directory]::CreateDirectory($strTarget)
        $strLinkType = if ($script:boolWindows) { 'Junction' } else { 'SymbolicLink' }
        $null = New-Item -ItemType $strLinkType -Path $strLinkedDirectory -Target $strTarget
        { & $script:strInventoryTool -Mode Discover @script:hashtableInventory } | Should -Throw '*Linked entries*'
    }

    It 'rejects missing, malformed, unowned, duplicate, and case-inexact inventories' {
        { & $script:strInventoryTool -Mode Read @script:hashtableInventory } | Should -Throw
        Set-Content -LiteralPath (Join-Path $script:strTests 'Owned.Tests.ps1') -Value '# ordinary owned test'
        Set-Content -LiteralPath (Join-Path $script:strCheckout 'Outside.Tests.ps1') -Value '# outside the test root'
        foreach ($strJson in @(
                '{',
                '{"version":true,"root":"tests","files":["Owned.Tests.ps1"]}',
                '{"version":1,"root":"tests","files":"Owned.Tests.ps1"}',
                '{"version":1,"root":"tests","files":[]}',
                '{"version":1,"root":"wrong","files":["Owned.Tests.ps1"]}',
                '{"version":1,"root":"tests","files":["../Outside.Tests.ps1"]}',
                '{"version":1,"root":"tests","files":["Owned.Tests.ps1","Owned.Tests.ps1"]}',
                '{"version":1,"root":"tests","files":["Owned.tests.ps1"]}'
            )) {
            [System.IO.File]::WriteAllText($script:hashtableInventory.InventoryPath, $strJson)
            { & $script:strInventoryTool -Mode Read @script:hashtableInventory } | Should -Throw
        }
    }

    It 'fails if a selected file disappears and a late file takes its place' {
        $strSelected = Join-Path $script:strTests 'Owned.Tests.ps1'
        Set-Content -LiteralPath $strSelected -Value '# ordinary owned test'
        & $script:strInventoryTool -Mode Discover @script:hashtableInventory | Should -Be 1
        Remove-Item -LiteralPath $strSelected
        Set-Content -LiteralPath (Join-Path $script:strTests 'Late.Tests.ps1') -Value '# replacement test'
        { & $script:strInventoryTool -Mode Read @script:hashtableInventory } | Should -Throw
    }

    It 'fails if the selected file loses its exact suffix after discovery' {
        $strSelected = Join-Path $script:strTests 'Owned.Tests.ps1'
        $strTemporary = Join-Path $script:strTests 'renaming.ps1'
        Set-Content -LiteralPath $strSelected -Value '# ordinary owned test'
        & $script:strInventoryTool -Mode Discover @script:hashtableInventory | Should -Be 1
        [System.IO.File]::Move($strSelected, $strTemporary)
        [System.IO.File]::Move($strTemporary, (Join-Path $script:strTests 'Owned.tests.ps1'))
        { & $script:strInventoryTool -Mode Read @script:hashtableInventory } | Should -Throw
    }

    It 'propagates unreadable inventory and test input errors' {
        $strSelected = Join-Path $script:strTests 'Owned.Tests.ps1'
        Set-Content -LiteralPath $strSelected -Value '# ordinary owned test'
        $objHandle = [System.IO.File]::Open($strSelected, [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
        try {
            { & $script:strInventoryTool -Mode Discover @script:hashtableInventory } | Should -Throw
        } finally {
            $objHandle.Dispose()
        }

        & $script:strInventoryTool -Mode Discover @script:hashtableInventory | Should -Be 1
        $objHandle = [System.IO.File]::Open(
            $script:hashtableInventory.InventoryPath,
            [System.IO.FileMode]::Open,
            [System.IO.FileAccess]::ReadWrite,
            [System.IO.FileShare]::None
        )
        try {
            { & $script:strInventoryTool -Mode Read @script:hashtableInventory } | Should -Throw
        } finally {
            $objHandle.Dispose()
        }
    }
}
