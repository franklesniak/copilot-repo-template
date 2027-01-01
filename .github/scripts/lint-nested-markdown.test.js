const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');

const linterPath = path.resolve(__dirname, 'lint-nested-markdown.js');
const repoRoot = path.resolve(__dirname, '../..');
const linter = require(linterPath);

function nestedDocument(depth, body = 'text\n') {
    for (let level = 0; level < depth; level++) {
        const fence = '`'.repeat(level + 3);
        body = `${fence}markdown\n${body}${fence}\n`;
    }
    return body;
}

test('nested Markdown budgets accept boundaries and reject excessive work', () => {
    assert.deepEqual(linter.extractMarkdownFencesRecursive('x'.repeat(1024 * 1024), 'bytes.md'), []);
    assert.throws(() => linter.extractMarkdownFencesRecursive('x'.repeat(1024 * 1024 + 1), 'bytes.md'), /source bytes limit/);
    assert.equal(linter.extractMarkdownFencesRecursive(nestedDocument(64), 'depth.md').length, 64);
    assert.throws(() => linter.extractMarkdownFencesRecursive(nestedDocument(65), 'depth.md'), /nesting depth limit/);
    const block = '```md\nx\n```\n';
    assert.equal(linter.extractMarkdownFencesRecursive(block.repeat(1024), 'blocks.md').length, 1024);
    assert.throws(() => linter.extractMarkdownFencesRecursive(block.repeat(1025), 'blocks.md'), /block count limit/);
    assert.equal(linter.extractMarkdownFencesRecursive(block, 'total.md', 0, 0, '', { blocks: 0, bytes: 8 * 1024 * 1024 - 2 }).length, 1);
    assert.throws(() => linter.extractMarkdownFencesRecursive(block, 'total.md', 0, 0, '', { blocks: 0, bytes: 8 * 1024 * 1024 - 1 }), /extracted bytes limit/);
    assert.throws(() => linter.extractMarkdownFencesRecursive(nestedDocument(16, 'x'.repeat(600000) + '\n'), 'overlap.md'), /extracted bytes limit/);
});

test('oversized file is rejected before reading and CLI reports budget failure', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-budget-');
    const input = writeFile(isolated.root, 'large.md', 'x'.repeat(1024 * 1024 + 1));
    let reads = 0;
    assert.throws(() => linter.extractMarkdownFences(input, isolated.root, {
        ...fs,
        readFileSync: () => { reads++; throw new Error('must not read'); }
    }), /source bytes limit/);
    assert.equal(reads, 0);
    const result = spawnSync(process.execPath, [isolated.executable, input], {
        cwd: isolated.root, encoding: 'utf8', timeout: 30000,
        env: { ...process.env, NODE_PATH: path.join(repoRoot, 'node_modules') }
    });
    assert.ifError(result.error);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /Markdown budget exceeded.*source bytes limit/);
});

test('removing each extraction budget is caught by independent negative inputs', (t) => {
    const cases = [
        ['Buffer.byteLength(content, \'utf8\') > MAX_MARKDOWN_BYTES', "'x'.repeat(1048577)", 'source bytes'],
        ['depth >= MAX_NESTING_DEPTH', 'nestedDocument(65)', 'nesting depth'],
        ['budget.blocks > MAX_EXTRACTED_BLOCKS', "'```md\\nx\\n```\\n'.repeat(1025)", 'block count'],
        ['budget.bytes > MAX_TOTAL_EXTRACTED_BYTES', "nestedDocument(16, 'x'.repeat(600000) + '\\n')", 'extracted bytes']
    ];
    for (const [predicate, input, label] of cases) {
        const mutant = createMutant(t, predicate, 'false', label.replaceAll(' ', '-'));
        const script = [
            "const assert = require('node:assert/strict');",
            'const subject = require(process.argv[1]);',
            nestedDocument.toString(),
            `assert.throws(() => subject.extractMarkdownFencesRecursive(${input}, 'fixture.md'), /${label} limit/);`
        ].join('\n');
        assertMutantDetected(runMutant(mutant, script), label);
    }
});

function makeTempDir(t, prefix = 'nested-markdown-') {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
    t.after(() => fs.rmSync(directory, { force: true, recursive: true }));
    return fs.realpathSync(directory);
}

function makeIsolatedCliRepository(t, prefix) {
    const root = makeTempDir(t, prefix);
    const executable = path.join(root, '.github/scripts/lint-nested-markdown.js');
    fs.mkdirSync(path.dirname(executable), { recursive: true });
    fs.copyFileSync(linterPath, executable);
    return { executable, root };
}

function fixtureGit(root, args, {
    encoding = 'utf8', env = linter.gitDiscoveryEnvironment(), spawn = spawnSync
} = {}) {
    const result = spawn('git', [
        '-c', 'core.fsmonitor=', '-c', 'core.useBuiltinFSMonitor=false', ...args
    ], {
        cwd: root, encoding, timeout: 30000, env
    });
    assert.ifError(result.error);
    assert.equal(result.status, 0, String(result.stderr));
    return result;
}

function git(root, ...args) {
    fixtureGit(root, args);
}

function initGitRepository(root) {
    git(root, 'init', '--quiet', '--template=');
    const excludesFile = writeFile(root, '.git/global-excludes', '');
    git(root, 'config', '--local', 'core.excludesFile', excludesFile);
}

test('fixture Git applies its monitor prefix independently of native override support', () => {
    const root = path.join(os.tmpdir(), 'nested-markdown-owned-fixture');
    const env = { FIXTURE_ONLY: 'owned' };
    for (const encoding of ['utf8', null]) {
        let calls = 0;
        const spawn = (command, args, options) => {
            calls++;
            assert.equal(command, 'git');
            assert.deepEqual(args, [
                '-c', 'core.fsmonitor=', '-c', 'core.useBuiltinFSMonitor=false',
                'config', '-z', '--get', 'core.fsmonitor'
            ]);
            assert.deepEqual(options, { cwd: root, encoding, timeout: 30000, env });
            return { status: 0, stdout: encoding === null ? Buffer.from([0]) : '\0', stderr: '' };
        };
        const result = fixtureGit(root, ['config', '-z', '--get', 'core.fsmonitor'], { encoding, env, spawn });
        assert.equal(calls, 1);
        assert.deepEqual(result.stdout, encoding === null ? Buffer.from([0]) : '\0');
    }
});

test('fixture Git overrides ambient monitors without changing configuration', (t) => {
    const root = makeTempDir(t, 'nested-markdown-git-fixture-');
    initGitRepository(root);
    const version = fixtureGit(root, ['--version']).stdout.match(/^git version (\d+)\.(\d+)(?:[.\s]|$)/);
    assert.ok(version, 'Git must report its version before the owned override control.');
    if (Number(version[1]) < 2 || (Number(version[1]) === 2 && Number(version[2]) < 32)) {
        t.skip('Owned global/system configuration overrides require Git 2.32 or newer.');
        return;
    }
    const globalConfig = writeFile(root, 'ambient-global.cfg', '');
    const systemConfig = writeFile(root, 'ambient-system.cfg', '');
    const localConfig = path.join(root, '.git/config');
    const localBefore = fs.readFileSync(localConfig);
    for (const scope of ['global', 'system']) {
        const monitorConfig = '[core]\nfsmonitor = fixture-monitor\nuseBuiltinFSMonitor = true\n';
        writeFile(root, 'ambient-global.cfg', scope === 'global' ? monitorConfig : '');
        writeFile(root, 'ambient-system.cfg', scope === 'system' ? monitorConfig : '');
        const globalBefore = fs.readFileSync(globalConfig);
        const systemBefore = fs.readFileSync(systemConfig);
        const env = {
            ...linter.gitDiscoveryEnvironment(),
            GIT_CONFIG_GLOBAL: globalConfig,
            GIT_CONFIG_SYSTEM: systemConfig,
            GIT_CONFIG_NOSYSTEM: '0'
        };
        for (const [setting, ambientValue, expectedValue] of [
            ['core.fsmonitor', 'fixture-monitor', ''],
            ['core.useBuiltinFSMonitor', 'true', 'false']
        ]) {
            // Read-only control: prove that each owned ambient value is present.
            const ambient = spawnSync('git', ['config', '-z', '--get', setting], {
                cwd: root, encoding: 'utf8', timeout: 30000, env
            });
            assert.ifError(ambient.error);
            assert.equal(ambient.status, 0, ambient.stderr);
            assert.equal(ambient.stdout, `${ambientValue}\0`, `${scope}/${setting}`);
            for (const encoding of ['utf8', null]) {
                const result = fixtureGit(root, ['config', '-z', '--get', setting], { encoding, env });
                const expected = `${expectedValue}\0`;
                assert.deepEqual(result.stdout, encoding === null ? Buffer.from(expected) : expected,
                    `${scope}/${setting}`);
            }
        }
        assert.deepEqual(fs.readFileSync(globalConfig), globalBefore);
        assert.deepEqual(fs.readFileSync(systemConfig), systemBefore);
        assert.deepEqual(fs.readFileSync(localConfig), localBefore);
    }
});

function runCli(isolated, args = [], cwd = isolated.root) {
    const result = spawnSync(process.execPath, [isolated.executable, ...args], {
        cwd,
        encoding: 'utf8',
        env: {
            ...linter.gitDiscoveryEnvironment(),
            GIT_CEILING_DIRECTORIES: path.dirname(isolated.root),
            NODE_PATH: path.join(repoRoot, 'node_modules')
        },
        timeout: 30000
    });
    assert.ifError(result.error);
    return result;
}

function isWithin(parent, candidate) {
    const relative = path.relative(parent, candidate);
    return relative === '' || (!relative.startsWith(`..${path.sep}`) && relative !== '..' && !path.isAbsolute(relative));
}

test('CLI fixture placement guard identifies product-repository descendants', () => {
    assert.equal(isWithin(repoRoot, path.join(repoRoot, '.nested-markdown-would-race')), true);
});

function writeFile(root, relativePath, content = '') {
    const filePath = path.join(root, ...relativePath.split('/'));
    fs.mkdirSync(path.dirname(filePath), { recursive: true });
    fs.writeFileSync(filePath, content);
    return filePath;
}

function relativePaths(root, files) {
    return files.map((file) => path.relative(root, file).split(path.sep).join('/')).sort();
}

function tryDirectoryLink(target, linkPath) {
    try {
        fs.symlinkSync(target, linkPath, process.platform === 'win32' ? 'junction' : 'dir');
        return null;
    } catch (error) {
        if (error.code === 'EPERM' || error.code === 'EACCES' || error.code === 'ENOTSUP') {
            return error;
        }
        throw error;
    }
}

function replaceMutationTarget(source, pattern, replacement, label) {
    if (typeof pattern === 'string') {
        assert.equal(source.split(pattern).length - 1, 1,
            `Expected one literal mutation target for ${label}.`);
    }
    const changed = source.replace(pattern, replacement);
    assert.notEqual(changed, source, `Mutation did not match for ${label}.`);
    return changed;
}

test('literal mutation targets reject duplicate and missing guards', () => {
    const target = "error?.code !== 'ERR_REQUIRE_ESM'";
    const first = `function first(error) { return ${target}; }\n`;
    const second = `function second(error) { return ${target}; }\n`;
    assert.equal(replaceMutationTarget(first, target, 'false', 'single'),
        'function first(error) { return false; }\n');
    assert.throws(() => replaceMutationTarget(first + second, target, 'false', 'duplicate'),
        /Expected one literal mutation target for duplicate/);
    assert.throws(() => replaceMutationTarget('function first() {}', target, 'false', 'missing'),
        /Expected one literal mutation target for missing/);
});

function createMutant(t, pattern, replacement, label) {
    const source = fs.readFileSync(linterPath, 'utf8');
    const changed = replaceMutationTarget(source, pattern, replacement, label);
    const directory = makeTempDir(t, `nested-markdown-mutant-${label}-`);
    return writeFile(directory, 'lint-nested-markdown.js', changed);
}

function runMutant(mutantPath, script, args = []) {
    return spawnSync(process.execPath, ['-e', script, mutantPath, ...args], {
        encoding: 'utf8',
        env: { ...process.env, NODE_PATH: path.join(repoRoot, 'node_modules') },
        timeout: 30000
    });
}

function assertMutantDetected(result, label) {
    assert.ifError(result.error);
    assert.equal(result.status, 1, `${label} was not detected.\nstdout:\n${result.stdout}\nstderr:\n${result.stderr}`);
    assert.match(result.stderr, /AssertionError|ERR_ASSERTION/, label);
}

function runPreloadedCli(isolated, preload) {
    const result = spawnSync(process.execPath, ['--require', preload, isolated.executable, 'input.md'], {
        cwd: isolated.root,
        encoding: 'utf8',
        env: { ...linter.gitDiscoveryEnvironment(), NODE_PATH: path.join(repoRoot, 'node_modules') },
        timeout: 30000
    });
    assert.ifError(result.error);
    return result;
}

function assertSelectedConfigRejected(result, preferred, reason) {
    assert.equal(result.status, 1, 'Selected configuration guard must reject input.');
    assert.match(result.stderr, /Could not read config file/);
    assert.ok(result.stderr.includes(preferred), result.stderr);
    assert.ok(result.stderr.includes(reason), result.stderr);
    assert.doesNotMatch(result.stdout, /Linting 1 specified file/);
}

function assertConfigMutantDetected(t, isolated, preload, preferred, reason, target, replacement, label) {
    const source = fs.readFileSync(linterPath, 'utf8');
    assert.equal(source.split(target).length - 1, 1, `Expected one mutation target for ${label}.`);
    const mutant = createMutant(t, target, replacement, label);
    fs.copyFileSync(mutant, isolated.executable);
    const script = [
        "const assert = require('node:assert/strict');",
        "const { spawnSync } = require('node:child_process');",
        assertSelectedConfigRejected.toString(),
        'const [subject, root, preload, preferred, reason] = process.argv.slice(1);',
        "const result = spawnSync(process.execPath, ['--require', preload, subject, 'input.md'], {",
        "    cwd: root, encoding: 'utf8', env: process.env, timeout: 30000",
        '});',
        'assert.ifError(result.error);',
        'console.log(JSON.stringify({ status: result.status, stdout: result.stdout, stderr: result.stderr }));',
        'assertSelectedConfigRejected(result, preferred, reason);'
    ].join('\n');
    const result = runMutant(isolated.executable, script, [isolated.root, preload, preferred, reason]);
    assertMutantDetected(result, label);
    assert.match(result.stderr, /Selected configuration guard must reject input/);
    const observed = JSON.parse(result.stdout);
    assert.equal(observed.status, 0, 'The mutant must reach successful CLI linting, not a setup failure.');
    assert.match(observed.stdout, /Linting 1 specified file/);
    assert.match(observed.stdout, /Total nested Markdown blocks found: 1/);
}

test('runtime dependency failures retain the cause and actionable setup guidance', () => {
    const cause = Object.assign(new Error('synthetic missing package'), { code: 'MODULE_NOT_FOUND' });
    assert.throws(
        () => linter.loadRuntimeDependencies(() => { throw cause; }, repoRoot),
        (error) => {
            assert.equal(error.cause, cause);
            assert.match(error.message, /npm ci --ignore-scripts/);
            assert.match(error.message, /synthetic missing package/);
            return true;
        }
    );
});

test('runtime dependency loader does not relabel unrelated module errors', () => {
    const cause = Object.assign(new Error('synthetic package initialization defect'), { code: 'EINIT' });
    assert.throws(
        () => linter.loadRuntimeDependencies(() => { throw cause; }, repoRoot),
        (error) => error === cause
    );
});

function assertSynchronousRuntimeFailure(subject) {
    const cause = Object.assign(new Error('synthetic inner package initialization defect'), { code: 'EINIT' });
    let resolutions = 0;
    let imports = 0;
    const loader = (name) => {
        if (name === 'markdownlint/promise') {
            throw cause;
        }
        return require(name);
    };
    loader.resolve = (name) => {
        resolutions++;
        return require.resolve(name);
    };
    assert.throws(() => subject.loadRuntimeDependencies(loader, repoRoot, async (specifier) => {
        imports++;
        return import(specifier);
    }), (error) => error === cause);
    assert.equal(resolutions, 0, 'Unrelated synchronous failures must not resolve an ESM fallback.');
    assert.equal(imports, 0, 'Unrelated synchronous failures must not import an ESM fallback.');
}

test('inner synchronous runtime failures preserve identity without fallback and detect guard removal', (t) => {
    assertSynchronousRuntimeFailure(linter);
    const mutant = createMutant(t, "error?.code !== 'ERR_REQUIRE_ESM'", 'false', 'runtime-sync-error');
    const script = [
        "const assert = require('node:assert/strict');",
        'const repoRoot = process.cwd();',
        'const subject = require(process.argv[1]);',
        assertSynchronousRuntimeFailure.toString(),
        'assertSynchronousRuntimeFailure(subject);'
    ].join('\n');
    assertMutantDetected(runMutant(mutant, script), 'unrelated synchronous runtime error');
});

function assertSynchronousCliFailure(result) {
    assert.equal(result.status, 1, 'Unrelated dependency initialization must fail.');
    assert.match(result.stderr, /EINIT|synthetic inner package initialization defect/);
    assert.doesNotMatch(result.stderr, /npm ci --ignore-scripts/);
    assert.doesNotMatch(result.stdout, /Nested Markdown linting passed|Total nested Markdown/);
}

test('ordinary CLI rejects unrelated synchronous runtime failures and detects false-success fallback', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-sync-runtime-');
    writeFile(isolated.root, 'input.md', '```markdown\n# Heading\n```\n');
    const preload = writeFile(isolated.root, 'unrelated-runtime-preload.cjs', [
        "const Module = require('node:module');",
        'const originalLoad = Module._load;',
        'Module._load = function(name, ...args) {',
        "    if (name === 'markdownlint/promise') {",
        "        throw Object.assign(new Error('synthetic inner package initialization defect'), { code: 'EINIT' });",
        '    }',
        '    return originalLoad.call(this, name, ...args);',
        '};',
        ''
    ].join('\n'));
    assertSynchronousCliFailure(runPreloadedCli(isolated, preload));
    const mutant = createMutant(t, "error?.code !== 'ERR_REQUIRE_ESM'", 'false', 'runtime-sync-cli');
    fs.copyFileSync(mutant, isolated.executable);
    const observed = runPreloadedCli(isolated, preload);
    assert.equal(observed.status, 0, observed.stderr);
    assert.match(observed.stdout, /Total nested Markdown blocks found: 1/);
    assert.match(observed.stdout, /Nested Markdown linting passed/);
    assert.throws(() => assertSynchronousCliFailure(observed), /Unrelated dependency initialization must fail/);
});


function esmOnlyRuntimeLoader() {
    const loader = (name) => {
        if (name === 'markdownlint/promise') {
            throw Object.assign(new Error('synthetic require-only module boundary'), { code: 'ERR_REQUIRE_ESM' });
        }
        return require(name);
    };
    loader.resolve = require.resolve;
    return loader;
}

test('synchronous runtime loading retains the existing dependency interfaces', async () => {
    const lint = async () => ({ content: [] });
    const modules = {
        'markdown-it': require('markdown-it'),
        'markdownlint/promise': { lint },
        'jsonc-parser': require('jsonc-parser')
    };
    const dependencies = linter.loadRuntimeDependencies((name) => modules[name], repoRoot);
    assert.equal(dependencies.MarkdownIt, modules['markdown-it']);
    assert.equal(dependencies.jsoncParser, modules['jsonc-parser']);
    assert.equal(dependencies.lint, lint);
    await dependencies.initialize();
    assert.deepEqual(await dependencies.lint({}), { content: [] });
});

test('ESM-only loading imports the real lint API through CommonJS resolution', async () => {
    const dependencies = linter.loadRuntimeDependencies(esmOnlyRuntimeLoader(), repoRoot);
    await dependencies.initialize();
    const result = await dependencies.lint({ strings: { content: '# Heading\n' }, config: { default: true } });
    assert.deepEqual(result.content, []);
});

test('ESM initialization preserves resolved filename characters across lint calls', async (t) => {
    const root = makeTempDir(t, 'nested-markdown-runtime-url-');
    const modulePath = writeFile(root, '# lint module.mjs', [
        'let calls = 0;',
        'export async function lint(options) {',
        '    return { calls: ++calls, marker: options.marker };',
        '}',
        ''
    ].join('\n'));
    const loader = esmOnlyRuntimeLoader();
    let resolutions = 0;
    loader.resolve = (name) => {
        assert.equal(name, 'markdownlint/promise');
        resolutions++;
        return modulePath;
    };
    const dependencies = linter.loadRuntimeDependencies(loader, repoRoot);
    const [, first] = await Promise.all([
        dependencies.initialize(), dependencies.lint({ marker: 'first' })
    ]);
    assert.deepEqual(first, { calls: 1, marker: 'first' });
    assert.deepEqual(await dependencies.lint({ marker: 'second' }), { calls: 2, marker: 'second' });
    assert.equal(resolutions, 1);
});

test('successful ESM initialization shares its promise and invokes the importer once', async () => {
    let imports = 0;
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    const dependencies = linter.loadRuntimeDependencies(esmOnlyRuntimeLoader(), repoRoot, async () => {
        imports++;
        await gate;
        return { lint: async (options) => ({ marker: options.marker }) };
    });
    const first = dependencies.initialize();
    const overlapping = dependencies.initialize();
    assert.equal(first, overlapping);
    const linting = dependencies.lint({ marker: 'overlapping' });
    await Promise.resolve();
    assert.equal(imports, 1);
    release();
    await first;
    assert.deepEqual(await linting, { marker: 'overlapping' });
    assert.equal(dependencies.initialize(), first);
    assert.deepEqual(await dependencies.lint({ marker: 'later' }), { marker: 'later' });
    assert.equal(imports, 1, 'Overlapping and later successful calls must not attempt another import.');
});

test('nullish dependency failures retain their original synchronous and asynchronous values', async () => {
    for (const cause of [null, undefined]) {
        for (const failedModule of ['markdown-it', 'markdownlint/promise']) {
            const loader = (name) => {
                if (name === failedModule) {
                    throw cause;
                }
                return require(name);
            };
            loader.resolve = () => assert.fail('Nullish failures must not enter ESM fallback resolution.');
            assert.throws(() => linter.loadRuntimeDependencies(loader, repoRoot), (error) => error === cause);
        }
        const dependencies = linter.loadRuntimeDependencies(esmOnlyRuntimeLoader(), repoRoot, async () => {
            throw cause;
        });
        await assert.rejects(dependencies.initialize(), (error) => error === cause);
        await assert.rejects(dependencies.lint({}), (error) => error === cause);
    }
});

test('ESM loading retains missing-package causes and unrelated error identity', async () => {
    for (const code of ['MODULE_NOT_FOUND', 'ERR_MODULE_NOT_FOUND', 'EINIT', undefined]) {
        const cause = new Error('synthetic asynchronous dependency failure');
        if (code !== undefined) {
            cause.code = code;
        }
        let imports = 0;
        const dependencies = linter.loadRuntimeDependencies(esmOnlyRuntimeLoader(), repoRoot, async () => {
            imports++;
            throw cause;
        });
        const expected = (error) => {
            if (code === 'MODULE_NOT_FOUND' || code === 'ERR_MODULE_NOT_FOUND') {
                assert.equal(error.cause, cause);
                assert.match(error.message, /npm ci --ignore-scripts/);
                assert.ok(error.message.includes(repoRoot));
                assert.match(error.message, /synthetic asynchronous dependency failure/);
                return true;
            }
            return error === cause;
        };
        await assert.rejects(dependencies.initialize(), expected);
        await assert.rejects(dependencies.lint({}), expected);
        assert.equal(imports, 1, 'A rejected initialization remains rejected without a hidden retry.');
    }
});

test('ESM startup rejects a namespace without the required lint export', async () => {
    const dependencies = linter.loadRuntimeDependencies(esmOnlyRuntimeLoader(), repoRoot, async () => ({}));
    await assert.rejects(dependencies.initialize(), /markdownlint\/promise does not export a lint function/);
});

function runtimePreload(root, modulePath = require.resolve('markdownlint/promise')) {
    return writeFile(root, 'runtime-preload.cjs', [
        "const Module = require('node:module');",
        'const originalLoad = Module._load;',
        'const originalResolve = Module._resolveFilename;',
        'Module._load = function(name, ...args) {',
        "    if (name === 'markdownlint/promise') {",
        "        throw Object.assign(new Error('synthetic require-only module boundary'), { code: 'ERR_REQUIRE_ESM' });",
        '    }',
        '    return originalLoad.call(this, name, ...args);',
        '};',
        'Module._resolveFilename = function(name, ...args) {',
        `    if (name === 'markdownlint/promise') return ${JSON.stringify(modulePath)};`,
        '    return originalResolve.call(this, name, ...args);',
        '};',
        ''
    ].join('\n'));
}

test('forced ESM fallback runs the real installed lint library through the ordinary CLI', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-real-esm-cli-');
    const preload = runtimePreload(isolated.root);
    writeFile(isolated.root, 'input.md', '```markdown\n# Heading\n```\n');
    const positive = runPreloadedCli(isolated, preload);
    assert.equal(positive.status, 0, positive.stderr);
    assert.match(positive.stdout, /Total nested Markdown blocks found: 1/);
    assert.match(positive.stdout, /Nested Markdown linting passed/);
    writeFile(isolated.root, 'input.md', '```markdown\n#Heading\n```\n');
    const negative = runPreloadedCli(isolated, preload);
    assert.equal(negative.status, 1, negative.stderr);
    assert.match(negative.stdout, /MD018/);
    assert.match(negative.stdout, /Nested Markdown linting failed/);
});

test('ordinary CLI labels nullish asynchronous runtime failures without a classifier TypeError', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-nullish-runtime-');
    writeFile(isolated.root, 'input.md', '# Heading\n');
    for (const value of ['null', 'undefined']) {
        const modulePath = writeFile(isolated.root, value + ' runtime.mjs', `throw ${value};\n`);
        const result = runPreloadedCli(isolated, runtimePreload(isolated.root, modulePath));
        assert.equal(result.status, 1);
        assert.ok(result.stderr.includes(`Nested Markdown check failed: ${value}`), result.stderr);
        assert.doesNotMatch(result.stderr, /TypeError|Cannot read properties|npm ci --ignore-scripts/);
        assert.doesNotMatch(result.stdout, /Nested Markdown linting passed|Total nested Markdown/);
    }
});

test('zero-block CLI success still requires successful asynchronous dependency startup', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-runtime-startup-');
    writeFile(isolated.root, 'input.md', '# Heading\n');
    const positive = runCli(isolated, ['input.md']);
    assert.equal(positive.status, 0, positive.stderr);
    assert.match(positive.stdout, /Total nested Markdown blocks found: 0/);
    for (const kind of ['missing', 'initialization', 'export']) {
        const modulePath = path.join(isolated.root, kind + ' runtime.mjs');
        if (kind === 'initialization') {
            writeFile(isolated.root, kind + ' runtime.mjs', "throw new Error('synthetic asynchronous runtime failure');\n");
        } else if (kind === 'export') {
            writeFile(isolated.root, kind + ' runtime.mjs', 'export const unrelated = true;\n');
        }
        const preload = runtimePreload(isolated.root, modulePath);
        const result = runPreloadedCli(isolated, preload);
        assert.equal(result.status, 1, 'Runtime startup must fail before zero-block lint success.');
        assert.doesNotMatch(result.stdout, /No issues found|Nested Markdown linting passed|Total nested Markdown/);
        if (kind === 'missing') {
            assert.match(result.stderr, /npm ci --ignore-scripts/);
            assert.match(result.stderr, /Cannot find module/);
        } else {
            assert.doesNotMatch(result.stderr, /npm ci --ignore-scripts/);
            assert.match(result.stderr, kind === 'export'
                ? /markdownlint\/promise does not export a lint function/
                : /synthetic asynchronous runtime failure/);
        }
    }
});

test('removing asynchronous startup or its lint-export guard exposes false success', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-runtime-mutant-');
    writeFile(isolated.root, 'input.md', '# Heading\n');
    const modulePath = writeFile(isolated.root, 'failed runtime.mjs', "throw new Error('synthetic runtime failure');\n");
    const preload = runtimePreload(isolated.root, modulePath);
    const mutant = createMutant(t,
        '        await initializeRuntimeDependencies();',
        '        // Required dependency startup removed.', 'runtime-startup');
    fs.copyFileSync(mutant, isolated.executable);
    const script = [
        "const assert = require('node:assert/strict');",
        "const { spawnSync } = require('node:child_process');",
        'const [subject, preload, root] = process.argv.slice(1);',
        "const result = spawnSync(process.execPath, ['--require', preload, subject, 'input.md'], {",
        "    cwd: root, encoding: 'utf8', env: process.env, timeout: 30000",
        '});',
        'assert.ifError(result.error);',
        'console.log(JSON.stringify({ status: result.status, stdout: result.stdout }));',
        "assert.equal(result.status, 1, 'Runtime startup must fail before zero-block lint success.');"
    ].join('\n');
    const result = runMutant(isolated.executable, script, [preload, isolated.root]);
    assertMutantDetected(result, 'runtime startup');
    const observed = JSON.parse(result.stdout);
    assert.equal(observed.status, 0, 'The omitted-startup mutant reaches actual zero-block success.');
    assert.match(observed.stdout, /Total nested Markdown blocks found: 0/);
    assert.match(observed.stdout, /Nested Markdown linting passed/);

    const exportMutant = createMutant(t, "typeof imported.lint !== 'function'", 'false', 'runtime-export');
    const exportScript = [
        "const assert = require('node:assert/strict');",
        'const subject = require(process.argv[1]);',
        '(async () => {',
        '    const loader = (name) => {',
        "        if (name === 'markdownlint/promise') throw Object.assign(new Error('ESM only'), { code: 'ERR_REQUIRE_ESM' });",
        '        return require(name);',
        '    };',
        '    loader.resolve = require.resolve;',
        '    const dependencies = subject.loadRuntimeDependencies(loader, process.cwd(), async () => ({}));',
        '    await assert.rejects(dependencies.initialize(), /does not export a lint function/);',
        '})().catch((error) => { console.error(error); process.exit(1); });'
    ].join('\n');
    assertMutantDetected(runMutant(exportMutant, exportScript), 'runtime lint export');
});

test('direct execution reports dependency setup guidance when packages are unavailable', (t) => {
    const directory = makeTempDir(t, 'nested-markdown-no-dependencies-');
    const copy = path.join(directory, 'lint-nested-markdown.js');
    fs.copyFileSync(linterPath, copy);
    const result = spawnSync(process.execPath, [copy], {
        cwd: directory,
        encoding: 'utf8',
        env: { ...process.env, NODE_PATH: '' },
        timeout: 30000
    });
    assert.ifError(result.error);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /npm ci --ignore-scripts/);
    assert.match(result.stderr, /Cannot find module 'markdown-it'/);
});

test('JSONC configuration preserves comment-like text inside strings', (t) => {
    const root = makeTempDir(t);
    writeFile(root, '.markdownlint.jsonc', [
        '{',
        '  // A real JSONC comment.',
        '  "MD013": false,',
        '  "example": "https://example.test/path//kept"',
        '}',
        ''
    ].join('\n'));
    const config = linter.loadMarkdownlintConfig(root);
    assert.equal(config.MD013, false);
    assert.equal(config.example, 'https://example.test/path//kept');
});

test('CLI honors JSONC precedence, JSON fallback and default rules', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-config-');
    writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading.\n'));
    const fallback = writeFile(isolated.root, '.markdownlint.json', '{"MD026": false}\n');
    const preferred = writeFile(isolated.root, '.markdownlint.jsonc', '{ "MD026": true, } // Keep punctuation enabled.\n');

    const preferredResult = runCli(isolated, ['input.md']);
    assert.equal(preferredResult.status, 1, preferredResult.stdout + preferredResult.stderr);
    assert.match(preferredResult.stdout, /MD026/);

    fs.unlinkSync(preferred);
    const fallbackResult = runCli(isolated, ['input.md']);
    assert.equal(fallbackResult.status, 0, fallbackResult.stdout + fallbackResult.stderr);
    assert.match(fallbackResult.stdout, /Total nested Markdown blocks found: 1/);

    fs.unlinkSync(fallback);
    const defaultResult = runCli(isolated, ['input.md']);
    assert.equal(defaultResult.status, 1, defaultResult.stdout + defaultResult.stderr);
    assert.match(defaultResult.stdout, /MD026/);
    writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading\n'));
    assert.equal(runCli(isolated, ['input.md']).status, 0);
});

test('CLI preserves a single leading UTF-8 BOM in selected config handling', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-config-bom-');
    writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading.\n'));
    writeFile(isolated.root, '.markdownlint.json', '{"MD026": true}\n');
    const preferred = writeFile(
        isolated.root, '.markdownlint.jsonc', '\uFEFF{ "MD026": false, } // Disable punctuation.\n'
    );

    const accepted = runCli(isolated, ['input.md']);
    assert.equal(accepted.status, 0, accepted.stdout + accepted.stderr);
    assert.match(accepted.stdout, /Total nested Markdown blocks found: 1/);

    for (const invalidConfig of ['\uFEFF\uFEFF{"MD026": false}\n', '\uFEFF{"MD026": false} unexpected\n']) {
        fs.writeFileSync(preferred, invalidConfig);
        const rejected = runCli(isolated, ['input.md']);
        assert.equal(rejected.status, 1, rejected.stdout + rejected.stderr);
        assert.match(rejected.stderr, /Could not parse config file/);
        assert.ok(rejected.stderr.includes(preferred), rejected.stderr);
        assert.doesNotMatch(rejected.stdout, /Linting 1 specified file/);
    }
});

test('CLI fails when the preferred config cannot be read even if fallback is valid', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-unreadable-config-');
    writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading\n'));
    writeFile(isolated.root, '.markdownlint.json', '{}\n');
    const preferred = path.join(isolated.root, '.markdownlint.jsonc');
    fs.mkdirSync(preferred);

    const result = runCli(isolated, ['input.md']);
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.match(result.stderr, /Could not read config file/);
    assert.ok(result.stderr.includes(preferred), result.stderr);
    assert.doesNotMatch(result.stdout, /Linting 1 specified file/);
});

test('CLI rejects selected linked config metadata before reading', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-config-linked-metadata-');
    writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading.\n'));
    const preferred = writeFile(isolated.root, '.markdownlint.jsonc', '{"MD026": false}\n');
    writeFile(isolated.root, '.markdownlint.json', '{"MD026": false}\n');
    const positive = runCli(isolated, ['input.md']);
    assert.equal(positive.status, 0, positive.stdout + positive.stderr);
    const preload = writeFile(isolated.root, 'inject-linked-config.cjs', [
        "const fs = require('node:fs');",
        "const path = require('node:path');",
        `const target = ${JSON.stringify(preferred)};`,
        'const original = fs.lstatSync;',
        'fs.lstatSync = function(candidate, ...args) {',
        "    if (typeof candidate === 'string' && path.resolve(candidate) === target) {",
        '        return { isFile: () => false, isSymbolicLink: () => true };',
        '    }',
        '    return original.call(this, candidate, ...args);',
        '};',
        ''
    ].join('\n'));
    assertSelectedConfigRejected(runPreloadedCli(isolated, preload), preferred, 'non-symlink regular file');
    assertConfigMutantDetected(
        t, isolated, preload, preferred, 'non-symlink regular file',
        'fileSystem.lstatSync(configPath, { throwIfNoEntry: false })',
        'fileSystem.statSync(configPath, { throwIfNoEntry: false })',
        'selected-config-link'
    );
});

test('CLI rejects a selected read error despite a valid fallback', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-config-read-failure-');
    writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading.\n'));
    const preferred = writeFile(isolated.root, '.markdownlint.jsonc', '{"MD026": false}\n');
    writeFile(isolated.root, '.markdownlint.json', '{"MD026": false}\n');
    const positive = runCli(isolated, ['input.md']);
    assert.equal(positive.status, 0, positive.stdout + positive.stderr);
    const preload = writeFile(isolated.root, 'inject-config-read-failure.cjs', [
        "const fs = require('node:fs');",
        "const path = require('node:path');",
        `const target = ${JSON.stringify(preferred)};`,
        'const original = fs.readFileSync;',
        'fs.readFileSync = function(candidate, ...args) {',
        "    if (typeof candidate === 'string' && path.resolve(candidate) === target) {",
        "        const error = new Error('synthetic selected config denied');",
        "        error.code = 'EACCES';",
        '        throw error;',
        '    }',
        '    return original.call(this, candidate, ...args);',
        '};',
        ''
    ].join('\n'));
    assertSelectedConfigRejected(runPreloadedCli(isolated, preload), preferred, 'synthetic selected config denied');
    assertConfigMutantDetected(
        t, isolated, preload, preferred, 'synthetic selected config denied',
        'throw new Error(`Could not read config file ${configPath}: ${error.message}`, { cause: error });',
        'continue;',
        'selected-config-read'
    );
});

test('CLI fails when the selected config contains syntax errors', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-malformed-config-');
    writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading\n'));
    const fallback = writeFile(isolated.root, '.markdownlint.json', '{}\n');
    const preferred = writeFile(isolated.root, '.markdownlint.jsonc', '{ "default": false } unexpected\n');

    const preferredResult = runCli(isolated, ['input.md']);
    assert.equal(preferredResult.status, 1, preferredResult.stdout + preferredResult.stderr);
    assert.match(preferredResult.stderr, /Could not parse config file/);
    assert.ok(preferredResult.stderr.includes(preferred), preferredResult.stderr);
    assert.doesNotMatch(preferredResult.stdout, /Linting 1 specified file/);

    fs.writeFileSync(preferred, '// The selected configuration has no object.\n');
    const commentsOnlyResult = runCli(isolated, ['input.md']);
    assert.equal(commentsOnlyResult.status, 1, commentsOnlyResult.stdout + commentsOnlyResult.stderr);
    assert.match(commentsOnlyResult.stderr, /Could not parse config file/);
    assert.ok(commentsOnlyResult.stderr.includes(preferred), commentsOnlyResult.stderr);

    fs.unlinkSync(preferred);
    fs.writeFileSync(fallback, '{ "default": }\n');
    const fallbackResult = runCli(isolated, ['input.md']);
    assert.equal(fallbackResult.status, 1, fallbackResult.stdout + fallbackResult.stderr);
    assert.match(fallbackResult.stderr, /Could not parse config file/);
    assert.ok(fallbackResult.stderr.includes(fallback), fallbackResult.stderr);
});



test('selected configuration roots preserve objects and reject other parsed types', async (context) => {
    const roots = [
        ['array', '[]', false],
        ['null', 'null', false],
        ['number', '42', false],
        ['boolean true', 'true', false],
        ['boolean false', 'false', false],
        ['string', '"x"', false],
        ['object', '{"MD026":false}', true]
    ];
    const guard = "!config || typeof config !== 'object' || Array.isArray(config)";
    for (const configName of ['.markdownlint.jsonc', '.markdownlint.json']) {
        for (const [label, content, isObject] of roots) {
            await context.test(configName + ': ' + label, (subtest) => {
                const isolated = makeIsolatedCliRepository(subtest, 'nested-markdown-config-root-');
                writeFile(isolated.root, 'input.md', nestedDocument(1, isObject ? '# Heading.\n' : '# Heading\n'));
                if (configName.endsWith('jsonc')) {
                    writeFile(isolated.root, '.markdownlint.json', '{"MD026":true}\n');
                }
                const selected = writeFile(isolated.root, configName, content + '\n');
                if (isObject) {
                    assert.deepEqual(linter.loadMarkdownlintConfig(isolated.root), { MD026: false });
                    const accepted = runCli(isolated, ['input.md']);
                    assert.equal(accepted.status, 0, accepted.stdout + accepted.stderr);
                    assert.match(accepted.stdout, /Total nested Markdown blocks found: 1/);
                    return;
                }
                assert.throws(() => linter.loadMarkdownlintConfig(isolated.root), (error) => {
                    assert.match(error.message, /Could not parse config file/);
                    assert.ok(error.message.includes(selected), error.message);
                    assert.ok(error.cause instanceof Error);
                    assert.equal(error.cause.message, 'Expected a configuration object');
                    return true;
                });
                const assertRejected = (result) => {
                    assert.equal(result.status, 1, result.stdout + result.stderr);
                    assert.match(result.stderr, /Could not parse config file/);
                    assert.ok(result.stderr.includes(selected), result.stderr);
                    assert.match(result.stderr, /Expected a configuration object/);
                    assert.doesNotMatch(result.stdout, /Linting 1 specified file|Total nested Markdown blocks/);
                };
                assertRejected(runCli(isolated, ['input.md']));
                const source = fs.readFileSync(isolated.executable, 'utf8');
                assert.equal(source.split(guard).length, 2);
                fs.writeFileSync(isolated.executable, source.replace(guard, 'false'));
                const weakened = runCli(isolated, ['input.md']);
                assert.equal(weakened.status, 0, weakened.stdout + weakened.stderr);
                assert.match(weakened.stdout, /Total nested Markdown blocks found: 1/);
                assert.throws(() => assertRejected(weakened), (error) => error.code === 'ERR_ASSERTION');
            });
        }
    }
});

test('CLI rejects malformed UTF-8 in each selected configuration', async (context) => {
    const malformedSequences = [
        ['invalid leading byte', [0xff]],
        ['stray continuation byte', [0x80]],
        ['invalid continuation byte', [0xc3, 0x28]],
        ['overlong encoding', [0xc0, 0xaf]],
        ['encoded surrogate', [0xed, 0xa0, 0x80]],
        ['code point beyond Unicode', [0xf4, 0x90, 0x80, 0x80]]
    ];
    for (const configName of ['.markdownlint.jsonc', '.markdownlint.json']) {
        for (const [label, sequence] of malformedSequences) {
            await context.test(configName + ': ' + label, (subtest) => {
                const isolated = makeIsolatedCliRepository(subtest, 'nested-markdown-config-utf8-');
                writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading.\n'));
                if (configName.endsWith('jsonc')) {
                    writeFile(isolated.root, '.markdownlint.json', '{"MD026": false}\n');
                }
                const selectedPath = writeFile(isolated.root, configName, Buffer.concat([
                    Buffer.from('{"MD026":{"punctuation":"'),
                    Buffer.from(sequence),
                    Buffer.from('"}}\n')
                ]));
                const result = runCli(isolated, ['input.md']);
                assert.equal(result.status, 1, result.stdout + result.stderr);
                assert.match(result.stderr, /Could not read config file/);
                assert.ok(result.stderr.includes(selectedPath), result.stderr);
                assert.match(result.stderr, /Configuration is not valid UTF-8/);
                assert.doesNotMatch(result.stdout, /Linting 1 specified file/);
            });
        }
    }
    for (const [label, prefix, sequence] of [
        ['comment byte', '// ', [0xff]],
        ['truncated sequence at EOF', '{}\n// ', [0xe2, 0x82]]
    ]) {
        await context.test(label, (subtest) => {
            const isolated = makeIsolatedCliRepository(subtest, 'nested-markdown-config-comment-');
            writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading.\n'));
            writeFile(isolated.root, '.markdownlint.json', '{"MD026": false}\n');
            const selectedPath = writeFile(isolated.root, '.markdownlint.jsonc', Buffer.concat([
                Buffer.from(prefix),
                Buffer.from(sequence),
                Buffer.from(label === 'comment byte' ? '\n{"MD026":false}\n' : '')
            ]));
            const result = runCli(isolated, ['input.md']);
            assert.equal(result.status, 1, result.stdout + result.stderr);
            assert.match(result.stderr, /Could not read config file/);
            assert.ok(result.stderr.includes(selectedPath), result.stderr);
            assert.match(result.stderr, /Configuration is not valid UTF-8/);
            assert.doesNotMatch(result.stdout, /Linting 1 specified file/);
        });
    }
});

test('selected config UTF-8 rejection retains its cause before parsing', (context) => {
    const root = makeTempDir(context, 'nested-markdown-config-cause-');
    const selectedPath = writeFile(root, '.markdownlint.jsonc', Buffer.from([0xff]));
    let parserCalls = 0;
    assert.throws(() => linter.loadMarkdownlintConfig(root, fs, {
        parse() {
            parserCalls += 1;
            throw new Error('Parser must not receive malformed UTF-8');
        }
    }), (error) => {
        assert.match(error.message, /Could not read config file/);
        assert.ok(error.message.includes(selectedPath), error.message);
        assert.ok(error.cause instanceof Error);
        assert.equal(error.cause.message, 'Configuration is not valid UTF-8');
        return true;
    });
    assert.equal(parserCalls, 0);
});

test('CLI preserves valid config Unicode and the exact leading BOM policy', async (context) => {
    for (const configName of ['.markdownlint.jsonc', '.markdownlint.json']) {
        for (const leadingMark of ['', '\uFEFF']) {
            await context.test(configName + ': BOM count ' + leadingMark.length, (subtest) => {
                const isolated = makeIsolatedCliRepository(subtest, 'nested-markdown-config-valid-utf8-');
                writeFile(isolated.root, configName, leadingMark + '{"MD026":{"punctuation":"\u3002\uFFFD"}}\n');
                for (const punctuation of ['\u3002', '\uFFFD']) {
                    writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading' + punctuation + '\n'));
                    const detected = runCli(isolated, ['input.md']);
                    assert.equal(detected.status, 1, detected.stdout + detected.stderr);
                    assert.match(detected.stdout, /MD026/);
                    assert.doesNotMatch(detected.stderr, /Could not (?:read|parse) config file/);
                }
                writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading.\n'));
                const accepted = runCli(isolated, ['input.md']);
                assert.equal(accepted.status, 0, accepted.stdout + accepted.stderr);
                assert.match(accepted.stdout, /Total nested Markdown blocks found: 1/);
            });
        }
        await context.test(configName + ': two BOMs rejected', (subtest) => {
            const isolated = makeIsolatedCliRepository(subtest, 'nested-markdown-config-double-bom-');
            writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading\n'));
            const selectedPath = writeFile(isolated.root, configName, '\uFEFF\uFEFF{"MD026":false}\n');
            const result = runCli(isolated, ['input.md']);
            assert.equal(result.status, 1, result.stdout + result.stderr);
            assert.match(result.stderr, /Could not parse config file/);
            assert.ok(result.stderr.includes(selectedPath), result.stderr);
            assert.doesNotMatch(result.stdout, /Linting 1 specified file/);
        });
    }
});

test('CLI requires a Git work tree only for automatic discovery', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-without-git-');
    writeFile(isolated.root, 'input.md', nestedDocument(1, '# Heading\n'));

    const noGit = runCli(isolated);
    assert.equal(noGit.status, 1, noGit.stdout + noGit.stderr);
    assert.match(noGit.stderr, /Could not discover Markdown files in/);
    assert.ok(noGit.stderr.includes(isolated.root), noGit.stderr);

    const explicit = runCli(isolated, ['input.md']);
    assert.equal(explicit.status, 0, explicit.stdout + explicit.stderr);
    assert.match(explicit.stdout, /Total nested Markdown blocks found: 1/);
});

test('recursive extraction preserves nested Markdown fence depth', () => {
    const content = [
        '````markdown',
        '# Outer',
        '',
        '```markdown',
        '# Inner',
        '```',
        '````',
        ''
    ].join('\n');
    const blocks = linter.extractMarkdownFencesRecursive(content, 'fixture.md');
    assert.equal(blocks.length, 2);
    assert.deepEqual(blocks.map((block) => block.depth), [0, 1]);
    assert.deepEqual(blocks.map((block) => block.info), ['markdown', 'markdown']);
});

test('nested linting remains asynchronous and applies nested-only rules', async () => {
    let observed;
    const pending = linter.lintMarkdownContent('body\n', { MD013: false }, async (options) => {
        await Promise.resolve();
        observed = options;
        return { content: [] };
    });
    assert.equal(typeof pending.then, 'function');
    assert.deepEqual(await pending, { content: [] });
    assert.equal(observed.config.MD013, false);
    assert.equal(observed.config.MD041, false);
    assert.equal(observed.config.MD051, false);
});

test('regular files with spaces are canonicalized and readable no-block files succeed', (t) => {
    const parent = makeTempDir(t);
    const root = path.join(parent, 'repository with spaces');
    const input = writeFile(root, 'docs/file with spaces.md', '# Plain Markdown\n');
    const expected = fs.realpathSync(input);
    assert.equal(linter.validateMarkdownInput(root, input), expected);
    assert.deepEqual(linter.extractMarkdownFences(input, root), []);
});

test('read failures throw contextual errors and preserve their cause', (t) => {
    const root = makeTempDir(t);
    const input = writeFile(root, 'unreadable.md', '# Content\n');
    const cause = Object.assign(new Error('synthetic access denied'), { code: 'EACCES' });
    const fileSystem = {
        lstatSync: fs.lstatSync,
        realpathSync: fs.realpathSync,
        readFileSync() {
            throw cause;
        }
    };
    assert.throws(
        () => linter.extractMarkdownFences(input, root, fileSystem),
        (error) => {
            assert.equal(error.cause, cause);
            assert.match(error.message, /Could not read Markdown input/);
            assert.match(error.message, /unreadable\.md/);
            assert.match(error.message, /synthetic access denied/);
            return true;
        }
    );
});

test('rejected projected inputs are never read', () => {
    const root = path.resolve('projected-repository');
    const input = path.join(root, 'rules', 'candidate.mdc');
    const outside = path.resolve('projected-outside', 'outside.mdc');
    const sibling = path.resolve(`${root}-other`, 'sibling.mdc');
    const metadata = (symbolicLink, regularFile) => ({
        isSymbolicLink: () => symbolicLink,
        isFile: () => regularFile
    });
    const cases = [
        ['leaf symbolic link', metadata(true, true), outside, /non-symlink regular file/],
        ['directory', metadata(false, false), input, /non-symlink regular file/],
        ['outside target', metadata(false, true), outside, /outside the repository/],
        ['sibling-prefix target', metadata(false, true), sibling, /outside the repository/]
    ];

    for (const [label, inputMetadata, resolvedInput, expected] of cases) {
        let reads = 0;
        const fileSystem = {
            lstatSync: () => inputMetadata,
            realpathSync: (target) => path.resolve(target) === root ? root : resolvedInput,
            readFileSync: () => {
                reads += 1;
                return '';
            }
        };
        assert.throws(() => linter.extractMarkdownFences(input, root, fileSystem), expected, label);
        assert.equal(reads, 0, `${label} reached a content read.`);
    }
});

test('real leaf symbolic links are rejected before reads when supported', (t) => {
    const parent = makeTempDir(t);
    const root = path.join(parent, 'repository');
    const outside = writeFile(parent, 'outside.md', '# Outside\n');
    fs.mkdirSync(root);
    const link = path.join(root, 'linked.md');
    try {
        fs.symlinkSync(outside, link, 'file');
    } catch (error) {
        if (error.code === 'EPERM' || error.code === 'EACCES' || error.code === 'ENOTSUP') {
            t.skip(`File symbolic links are unavailable: ${error.code}`);
            return;
        }
        throw error;
    }
    assert.throws(() => linter.extractMarkdownFences(link, root), /non-symlink regular file/);
});

test('real parent-link escapes are rejected when directory links are supported', (t) => {
    const parent = makeTempDir(t);
    const root = path.join(parent, 'repository');
    const outside = path.join(parent, 'outside');
    fs.mkdirSync(root);
    writeFile(outside, 'escaped.md', '# Outside\n');
    const link = path.join(root, 'linked');
    const linkError = tryDirectoryLink(outside, link);
    if (linkError) {
        t.skip(`Directory links are unavailable: ${linkError.code}`);
        return;
    }
    assert.throws(
        () => linter.extractMarkdownFences(path.join(link, 'escaped.md'), root),
        /outside the repository/
    );
});

test('missing explicit files fail in the resolver and executable', (t) => {
    const root = makeTempDir(t);
    const missing = path.join(root, 'missing.md');
    assert.throws(() => linter.resolveFilePaths([missing], root), /ENOENT/);
    const result = spawnSync(process.execPath, [linterPath, missing], {
        cwd: repoRoot,
        encoding: 'utf8',
        timeout: 30000
    });
    assert.ifError(result.error);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /ENOENT/);
    assert.match(result.stderr, /missing\.md/);
});

test('explicit outside, sibling-prefix, and nonregular inputs fail validation', (t) => {
    const parent = makeTempDir(t);
    const root = path.join(parent, 'repository');
    const outside = writeFile(parent, 'outside.md', '# Outside\n');
    const sibling = writeFile(`${root}-other`, 'sibling.md', '# Sibling\n');
    fs.mkdirSync(root);
    const directory = path.join(root, 'docs');
    fs.mkdirSync(directory);

    assert.throws(() => linter.resolveFilePaths([outside], root), /outside the repository/);
    assert.throws(() => linter.resolveFilePaths([sibling], root), /outside the repository/);
    assert.throws(() => linter.resolveFilePaths([directory], root), /non-symlink regular file/);

    const result = spawnSync(process.execPath, [linterPath, outside], {
        cwd: repoRoot,
        encoding: 'utf8',
        timeout: 30000
    });
    assert.ifError(result.error);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /outside the repository/);
});

test('specific-file CLI accepts a repository file whose path contains spaces', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-cli-');
    const input = writeFile(isolated.root, 'docs/file with spaces.md', '# Plain Markdown\n');
    assert.equal(isWithin(repoRoot, isolated.root), false, 'CLI fixtures must stay outside the product repository.');
    const result = spawnSync(process.execPath, [isolated.executable, input], {
        cwd: isolated.root,
        encoding: 'utf8',
        env: { ...process.env, NODE_PATH: path.join(repoRoot, 'node_modules') },
        timeout: 30000
    });
    assert.ifError(result.error);
    assert.equal(result.status, 0, result.stderr);
    assert.match(result.stdout, /Linting 1 specified file/);
});

test('executable exits nonzero for a deterministic EACCES read failure', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-eacces-');
    const input = writeFile(isolated.root, 'fixtures/unreadable.md', '# Content\n');
    const preload = writeFile(isolated.root, 'fixtures/inject-eacces.cjs', [
        "const fs = require('fs');",
        "const path = require('path');",
        "const target = path.resolve(process.env.NESTED_MARKDOWN_UNREADABLE);",
        'const original = fs.readFileSync;',
        'fs.readFileSync = function(candidate, ...args) {',
        "    if (typeof candidate === 'string' && path.resolve(candidate) === target) {",
        "        const error = new Error('synthetic access denied');",
        "        error.code = 'EACCES';",
        '        throw error;',
        '    }',
        '    return original.call(this, candidate, ...args);',
        '};',
        ''
    ].join('\n'));
    assert.equal(isWithin(repoRoot, isolated.root), false, 'CLI fixtures must stay outside the product repository.');
    const result = spawnSync(process.execPath, ['--require', preload, isolated.executable, input], {
        cwd: isolated.root,
        encoding: 'utf8',
        env: {
            ...process.env,
            NESTED_MARKDOWN_UNREADABLE: input,
            NODE_PATH: path.join(repoRoot, 'node_modules')
        },
        timeout: 30000
    });
    assert.ifError(result.error);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /Could not read Markdown input/);
    assert.match(result.stderr, /synthetic access denied/);
});

test('CLI discovery applies Git ignore rules to untracked Markdown and retains tracked Markdown', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-git-');
    initGitRepository(isolated.root);
    writeFile(isolated.root, '.gitignore', 'tracked.md\nignored with spaces.md\n*.skip.md\n!keep.skip.md\n');
    writeFile(isolated.root, 'docs/.gitignore', 'local-ignore.mdc\n');
    writeFile(isolated.root, '.git/info/exclude', 'local-exclude.md\n');
    writeFile(isolated.root, '.git/global-excludes', 'global-exclude.md\n');
    const included = ['tracked.md', 'docs/untracked with spaces.mdc', 'keep.skip.md'];
    for (const filename of included) {
        writeFile(isolated.root, filename, nestedDocument(1, '# Heading\n'));
    }
    const deleted = writeFile(isolated.root, 'deleted.md', nestedDocument(1, '# Heading.\n'));
    git(isolated.root, 'add', '--force', '--', 'tracked.md', 'deleted.md');
    fs.unlinkSync(deleted);

    const ignored = [
        'ignored with spaces.md',
        'untracked.skip.md',
        'docs/local-ignore.mdc',
        'local-exclude.md',
        'global-exclude.md'
    ];
    for (const filename of ignored) {
        writeFile(isolated.root, filename, nestedDocument(1, '# Heading.\n'));
    }

    const result = runCli(isolated, [], path.join(isolated.root, 'docs'));
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(result.stdout, /Found 3 Markdown file\(s\) to scan/);
    assert.match(result.stdout, /Total nested Markdown blocks found: 3/);
    for (const filename of included) {
        assert.ok(result.stdout.includes(path.normalize(filename)), result.stdout);
    }
    for (const filename of ignored) {
        assert.ok(!result.stdout.includes(path.normalize(filename)), result.stdout);
    }

    const explicitResult = runCli(isolated, [path.join('..', 'ignored with spaces.md')], path.join(isolated.root, 'docs'));
    assert.equal(explicitResult.status, 1, explicitResult.stdout + explicitResult.stderr);
    assert.match(explicitResult.stdout, /Linting 1 specified file/);
    assert.match(explicitResult.stdout, /ignored with spaces\.md/);
    assert.match(explicitResult.stdout, /MD026/);
    assert.doesNotMatch(explicitResult.stdout, /tracked\.md|keep\.skip\.md/);
});

test('CLI discovery preserves literal newlines in Git filenames', { skip: process.platform === 'win32' }, (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-newlines-');
    initGitRepository(isolated.root);
    const filename = 'docs/line\nbreak.md';
    const input = writeFile(isolated.root, filename, nestedDocument(1, '# Heading\n'));
    git(isolated.root, 'add', '--', filename);

    const result = runCli(isolated);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(result.stdout, /Found 1 Markdown file\(s\) to scan/);
    assert.ok(result.stdout.includes(filename), result.stdout);

    fs.writeFileSync(input, nestedDocument(1, '# Heading.\n'));
    const explicitResult = runCli(isolated, [filename]);
    assert.equal(explicitResult.status, 1, explicitResult.stdout + explicitResult.stderr);
    assert.ok(explicitResult.stdout.includes(filename), explicitResult.stdout);
    assert.match(explicitResult.stdout, /MD026/);
});

test('discovery includes hidden Markdown and mdc while pruning irrelevant trees', async (t) => {
    const root = makeTempDir(t);
    initGitRepository(root);
    const included = [
        'README.md',
        'docs/visible.mdc',
        'docs/node_modules-guide.md',
        '.github/instructions/hidden.md',
        '.cursor/rules/hidden.mdc',
        '.hidden/nested.md'
    ];
    const excluded = [
        '.git/root.md',
        'nested/.git/nested.md',
        'node_modules/root.md',
        'nested/node_modules/nested.mdc',
        '.venv/root.md',
        'nested/.venv/nested.md',
        '.pytest_cache/root.md',
        'nested/.pytest_cache/nested.md',
        '.mypy_cache/root.md',
        'nested/.ruff_cache/nested.mdc',
        '__pycache__/root.md',
        'nested/__pycache__/nested.md'
    ];
    if (process.platform === 'win32' || process.platform === 'darwin') {
        included.push('docs/uppercase.MD');
        excluded.push('case-only/NODE_MODULES/uppercase.MD');
    } else {
        excluded.push('docs/uppercase.MD');
    }
    for (const file of [...included, ...excluded]) writeFile(root, file, '# Fixture\n');
    const discovered = await linter.findMarkdownFiles(root);
    assert.deepEqual(relativePaths(root, discovered), included.sort());
});

test('actual discovery does not follow a directory link outside the root', async (t) => {
    const parent = makeTempDir(t);
    const root = path.join(parent, 'repository');
    const outside = path.join(parent, 'outside');
    writeFile(root, 'visible.md', '# Visible\n');
    initGitRepository(root);
    writeFile(outside, 'escaped.md', '# Outside\n');
    const linkError = tryDirectoryLink(outside, path.join(root, 'linked'));
    if (linkError) {
        t.skip(`Directory links are unavailable: ${linkError.code}`);
        return;
    }
    const discovered = await linter.findMarkdownFiles(root);
    assert.deepEqual(relativePaths(root, discovered), ['visible.md']);
});

test('CLI discovery skips tracked input behind a directory link, and explicit input is rejected', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-tracked-link-');
    const outside = makeTempDir(t);
    initGitRepository(isolated.root);
    const input = writeFile(isolated.root, 'Linked/escaped.md', '# Tracked\n');
    git(isolated.root, 'add', '--', 'Linked/escaped.md');
    fs.unlinkSync(input);
    const link = path.join(isolated.root, 'Linked');
    fs.rmdirSync(link);
    writeFile(outside, 'escaped.md', '# Outside\n');
    const linkError = tryDirectoryLink(outside, link);
    if (linkError) {
        t.skip('Directory links are unavailable: ' + linkError.code);
        return;
    }
    const result = runCli(isolated);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(result.stdout, /Found 0 Markdown file\(s\) to scan/);
    const explicitResult = runCli(isolated, [path.join('Linked', 'escaped.md')]);
    assert.equal(explicitResult.status, 1, explicitResult.stdout + explicitResult.stderr);
    assert.match(explicitResult.stderr, /outside the repository/);
});

test('actual discovery rejects a leaf symbolic link when supported', async (t) => {
    const parent = makeTempDir(t);
    const root = path.join(parent, 'repository');
    const outside = writeFile(parent, 'outside.md', '# Outside\n');
    fs.mkdirSync(root);
    initGitRepository(root);
    const link = path.join(root, 'linked.md');
    try {
        fs.symlinkSync(outside, link, 'file');
    } catch (error) {
        if (error.code === 'EPERM' || error.code === 'EACCES' || error.code === 'ENOTSUP') {
            t.skip(`File symbolic links are unavailable: ${error.code}`);
            return;
        }
        throw error;
    }
    await assert.rejects(linter.findMarkdownFiles(root), /non-symlink regular file/);
});

function gitInventoryCommand(inventory) {
    return async (command, args, options) => {
        assert.equal(command, 'git');
        assert.equal(options.encoding, 'buffer');
        if (args[0] === '--version') {
            return { stdout: Buffer.from('git version 2.56.1\n') };
        }
        assert.deepEqual(args.slice(0, 4), ['-c', 'core.fsmonitor=false', '-c', 'core.useBuiltinFSMonitor=false']);
        if (args[4] === 'config') {
            return { stdout: Buffer.from('false\0') };
        }
        assert.equal(args[4], 'ls-files');
        return { stdout: inventory };
    };
}

async function assertGitInventoryNames(subject, root) {
    const names = ['\uFEFFhead.md', '\uFFFD.md', 'caf\u00E9.md'];
    const metadataPaths = [];
    const fileSystem = {
        lstatSync(candidate) {
            metadataPaths.push(candidate);
            return { isFile: () => true, isDirectory: () => false, isSymbolicLink: () => false };
        },
        realpathSync: (candidate) => path.resolve(candidate)
    };
    const inventory = Buffer.from(names.join('\0') + '\0');
    const files = await subject.findMarkdownFiles(root, gitInventoryCommand(inventory), fileSystem);
    assert.deepEqual(files, names.map((name) => path.join(root, name)));
    assert.ok(metadataPaths.includes(path.join(root, names[0])));
    assert.ok(!metadataPaths.includes(path.join(root, 'head.md')));
}

async function assertGitInventoryMalformed(subject, root, inventory) {
    let metadataCalls = 0;
    const fileSystem = {
        lstatSync() {
            metadataCalls++;
            return { isFile: () => true, isDirectory: () => false, isSymbolicLink: () => false };
        },
        realpathSync: (candidate) => path.resolve(candidate)
    };
    await assert.rejects(subject.findMarkdownFiles(root, gitInventoryCommand(inventory), fileSystem), (error) => {
        assert.match(error.message, /Could not discover Markdown files/);
        assert.ok(error.message.includes(root));
        assert.ok(error.cause instanceof TypeError);
        return true;
    });
    assert.equal(metadataCalls, 0, 'Malformed inventory reached filesystem metadata.');
}

test('Git inventory preserves valid UTF-8, literal leading BOM and replacement characters', async () => {
    await assertGitInventoryNames(linter, path.resolve('projected-byte-discovery-root'));
});

test('Git inventory rejects malformed UTF-8 before filesystem metadata', async (t) => {
    for (const [label, sequence] of [
        ['invalid leading byte', [0xff]],
        ['stray continuation byte', [0x80]],
        ['invalid continuation byte', [0xc3, 0x28]],
        ['overlong encoding', [0xc0, 0xaf]],
        ['encoded surrogate', [0xed, 0xa0, 0x80]],
        ['code point beyond Unicode', [0xf4, 0x90, 0x80, 0x80]]
    ]) {
        await t.test(label, async () => {
            const inventory = Buffer.concat([Buffer.from('valid.md\0'), Buffer.from(sequence), Buffer.from('.md\0')]);
            await assertGitInventoryMalformed(linter, path.resolve('projected-byte-discovery-root'), inventory);
        });
    }
});

test('both Git inventory decoder mutants are detected by the byte contracts', (t) => {
    const target = "new TextDecoder('utf-8', { fatal: true, ignoreBOM: true })";
    assert.equal(fs.readFileSync(linterPath, 'utf8').split(target).length - 1, 1);
    for (const [label, replacement, assertion] of [
        ['nonfatal', target.replace('fatal: true', 'fatal: false'),
            'assertGitInventoryMalformed(subject, root, Buffer.from([255, 46, 109, 100, 0]))'],
        ['stripped-bom', target.replace('ignoreBOM: true', 'ignoreBOM: false'),
            'assertGitInventoryNames(subject, root)']
    ]) {
        const mutant = createMutant(t, target, replacement, 'git-inventory-' + label);
        const script = [
            "const assert = require('node:assert/strict');",
            "const path = require('node:path');",
            'const subject = require(process.argv[1]);',
            "const root = path.resolve('projected-byte-discovery-root');",
            gitInventoryCommand.toString(),
            assertGitInventoryNames.toString(),
            assertGitInventoryMalformed.toString(),
            assertion + '.catch((error) => { console.error(error); process.exitCode = 1; });'
        ].join('\n');
        assertMutantDetected(runMutant(mutant, script), 'Git inventory ' + label);
    }
});

test('real Git and ordinary CLI preserve a literal leading BOM filename', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-git-bom-');
    initGitRepository(isolated.root);
    writeFile(isolated.root, '.markdownlint.jsonc', '{}\n');
    writeFile(isolated.root, '\uFEFFhead.md', nestedDocument(1, '# Heading\n'));
    const result = runCli(isolated);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(result.stdout, /Found 1 Markdown file\(s\) to scan/);
    assert.match(result.stdout, /Total nested Markdown blocks found: 1/);
});

function writeRawFilenameFixture(context, filename, content, fileSystem = fs) {
    try {
        fileSystem.writeFileSync(filename, content);
    } catch (error) {
        if (!['EINVAL', 'ENOENT', 'ENOTSUP', 'EILSEQ'].includes(error.code)) {
            throw error;
        }
        context.skip('Raw malformed filename bytes are unavailable: ' + error.code);
        return false;
    }
    return true;
}

test('raw filename creation recognizes only explicit capability refusals', async (context) => {
    const filename = Buffer.from([0x66, 0xff, 0x2e, 0x6d, 0x64]);
    const content = 'fixture';
    const writes = [];
    const skips = [];
    assert.equal(writeRawFilenameFixture(
        { skip: (reason) => skips.push(reason) }, filename, content,
        { writeFileSync: (...args) => writes.push(args) }
    ), true);
    assert.deepEqual(writes, [[filename, content]]);
    assert.deepEqual(skips, []);
    for (const code of ['EINVAL', 'ENOENT', 'ENOTSUP', 'EILSEQ']) {
        await context.test(code, () => {
            const refusal = Object.assign(new Error('synthetic filename refusal'), { code });
            const reasons = [];
            let writeCalls = 0;
            assert.equal(writeRawFilenameFixture(
                { skip: (reason) => reasons.push(reason) }, filename, content,
                { writeFileSync() { writeCalls++; throw refusal; } }
            ), false);
            assert.equal(writeCalls, 1);
            assert.deepEqual(reasons, ['Raw malformed filename bytes are unavailable: ' + code]);
        });
    }
    for (const code of ['EACCES', 'EIO', 'ENOSPC', 'ERR_ASSERTION', undefined]) {
        await context.test(code || 'uncoded error', () => {
            const failure = code === 'ERR_ASSERTION'
                ? new assert.AssertionError({ message: 'synthetic assertion failure' })
                : Object.assign(new Error('synthetic unrelated failure'), code ? { code } : {});
            const reasons = [];
            let writeCalls = 0;
            assert.throws(() => writeRawFilenameFixture(
                { skip: (reason) => reasons.push(reason) }, filename, content,
                { writeFileSync() { writeCalls++; throw failure; } }
            ), (error) => error === failure);
            assert.equal(writeCalls, 1);
            assert.deepEqual(reasons, []);
        });
    }
});

test('real Git malformed filename fails the ordinary CLI and exposes the nonfatal mutant', (t) => {
    const isolated = makeIsolatedCliRepository(t, 'nested-markdown-git-invalid-');
    initGitRepository(isolated.root);
    writeFile(isolated.root, '.markdownlint.jsonc', '{}\n');
    const leaf = Buffer.from([0xff, 46, 109, 100]);
    const filename = Buffer.concat([Buffer.from(isolated.root + path.sep), leaf]);
    if (!writeRawFilenameFixture(t, filename, nestedDocument(1, '# Heading\n'))) {
        return;
    }
    if (!fs.readdirSync(isolated.root, { encoding: 'buffer' }).some((entry) => entry.equals(leaf))) {
        t.skip('The filesystem does not preserve raw malformed filename bytes.');
        return;
    }
    const inventory = fixtureGit(isolated.root, [
        'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', '*.md'
    ], { encoding: null });
    assert.deepEqual(inventory.stdout, Buffer.concat([leaf, Buffer.from([0])]));
    const result = runCli(isolated);
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.match(result.stderr, /Could not discover Markdown files/);
    assert.doesNotMatch(result.stdout, /Found \d+ Markdown file|Total nested Markdown blocks/);

    const target = "new TextDecoder('utf-8', { fatal: true, ignoreBOM: true })";
    const mutant = createMutant(t, target, target.replace('fatal: true', 'fatal: false'), 'real-git-nonfatal');
    fs.copyFileSync(mutant, isolated.executable);
    const weakened = runCli(isolated);
    assert.equal(weakened.status, 0, weakened.stdout + weakened.stderr);
    assert.match(weakened.stdout, /Found 0 Markdown file\(s\) to scan/);
    assert.match(weakened.stdout, /Total nested Markdown blocks found: 0/);
});

test('temporary-root aliases preserve selected configuration CLI controls', (t) => {
    const physical = makeTempDir(t, 'nested-markdown-alias-target-');
    const alias = path.join(makeTempDir(t, 'nested-markdown-alias-parent-'), 'alias');
    const linkError = tryDirectoryLink(physical, alias);
    if (linkError) {
        t.skip(`Directory aliases are unavailable: ${linkError.code}`);
        return;
    }
    const environment = { ...process.env, TMPDIR: alias, TEMP: alias, TMP: alias };
    delete environment.NODE_TEST_CONTEXT;
    // The two selected controls contain six sequential 30-second subprocess stages.
    // Keep those limits and allow startup within this outer runner's bounded budget.
    const result = spawnSync(process.execPath, [
        '--test', '--test-reporter=tap',
        '--test-name-pattern=^CLI (rejects selected linked config metadata before reading|rejects a selected read error despite a valid fallback)$',
        __filename
    ], {
        cwd: repoRoot, encoding: 'utf8', timeout: 210000,
        env: environment
    });
    assert.ifError(result.error);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(result.stdout, /# pass 2\b/);
    assert.match(result.stdout, /# fail 0\b/);
    assert.match(result.stdout, /# skipped 0\b/);
});

test('every injected discovery result passes through the input boundary', async () => {
    const root = path.resolve('projected-discovery-root');
    const commands = [];
    const gitCommand = async (command, args, options) => {
        assert.equal(command, 'git');
        assert.equal(options.cwd, root);
        commands.push(args);
        if (args[0] === '--version') {
            return { stdout: Buffer.from('git version 2.56.1\n') };
        }
        if (args[4] === 'config') {
            return { stdout: Buffer.from('false\0') };
        }
        return { stdout: Buffer.from('linked.mdc\0') };
    };
    const fileSystem = {
        lstatSync: () => ({ isFile: () => true, isDirectory: () => false, isSymbolicLink: () => true }),
        realpathSync: (target) => path.resolve(target)
    };
    await assert.rejects(
        linter.findMarkdownFiles(root, gitCommand, fileSystem),
        /non-symlink regular file/
    );
    assert.deepEqual(commands.map((args) => args.slice(0, 10)), [
        ['--version'],
        ['-c', 'core.fsmonitor=false', '-c', 'core.useBuiltinFSMonitor=false', 'config', '-z', '--get', 'core.fsmonitor'],
        ['-c', 'core.fsmonitor=false', '-c', 'core.useBuiltinFSMonitor=false', 'config', '-z', '--get', 'core.useBuiltinFSMonitor'],
        ['-c', 'core.fsmonitor=false', '-c', 'core.useBuiltinFSMonitor=false', 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--']
    ]);
});

test('Git discovery uses its own worktree and pathspec settings', async () => {
    const keep = {
        PATH: 'fixture Git path',
        GIT_CONFIG_GLOBAL: 'fixture global config',
        GIT_CONFIG_SYSTEM: 'fixture system config',
        GIT_CONFIG_NOSYSTEM: '1'
    };
    const directoryKey = process.platform === 'win32' ? 'Git_Dir' : 'GIT_DIR';
    const environment = {
        ...keep,
        [directoryKey]: 'fixture repository override',
        GIT_WORK_TREE: 'fixture worktree override',
        GIT_INDEX_FILE: 'fixture index override',
        GIT_CONFIG_COUNT: '1',
        GIT_CONFIG_KEY_0: 'core.excludesFile',
        GIT_CONFIG_VALUE_0: 'fixture invocation config',
        GIT_LITERAL_PATHSPECS: '1',
        GIT_GLOB_PATHSPECS: '1',
        GIT_NOGLOB_PATHSPECS: '1',
        GIT_ICASE_PATHSPECS: '1'
    };
    const original = { ...environment };
    const commands = [];
    const gitCommand = async (command, args, options) => {
        assert.equal(command, 'git');
        assert.equal(options.cwd, repoRoot);
        assert.deepEqual(options.env, keep);
        commands.push(args);
        if (args[0] === '--version') {
            return { stdout: Buffer.from('git version 2.56.1\n') };
        }
        return { stdout: Buffer.from(args[4] === 'config' ? 'false\0' : '') };
    };
    assert.deepEqual(await linter.findMarkdownFiles(repoRoot, gitCommand, fs, environment), []);
    assert.equal(commands.length, 4);
    assert.deepEqual(environment, original);
});

async function legacyMonitorActivations(subject, ambientEnabled) {
    let activations = 0;
    const gitCommand = async (_command, args) => {
        if (args[0] === '--version') {
            return { stdout: Buffer.from('git version 2.35.1.windows.2\n') };
        }
        // Model the independently enabled legacy mode in the inspected 2.35 source.
        const settings = new Map([
            ['core.fsmonitor', 'fixture-monitor'],
            ['core.useBuiltinFSMonitor', ambientEnabled ? 'true' : 'false']
        ]);
        let commandIndex = 0;
        while (args[commandIndex] === '-c') {
            const assignment = args[commandIndex + 1];
            const separator = assignment.indexOf('=');
            settings.set(assignment.slice(0, separator), assignment.slice(separator + 1));
            commandIndex += 2;
        }
        if (args[commandIndex] === 'config') {
            return { stdout: Buffer.from(`${settings.get(args.at(-1))}\0`) };
        }
        assert.equal(args[commandIndex], 'ls-files');
        if (settings.get('core.useBuiltinFSMonitor') === 'true') {
            activations++;
        }
        return { stdout: Buffer.alloc(0) };
    };
    assert.deepEqual(await subject.findMarkdownFiles(repoRoot, gitCommand), []);
    return activations;
}

async function legacyReadbackOutcome(subject, version, legacyReadback) {
    let indexReads = 0;
    const gitCommand = async (_command, args) => {
        if (args[0] === '--version') {
            return { stdout: Buffer.from(version + '\n') };
        }
        if (args.includes('config')) {
            if (args.at(-1) === 'core.useBuiltinFSMonitor') {
                return { stdout: Buffer.from(legacyReadback) };
            }
            return { stdout: Buffer.from(args.includes('core.fsmonitor=false') ? 'false\0' : '\0') };
        }
        indexReads++;
        return { stdout: Buffer.alloc(0) };
    };
    let error = null;
    try {
        await subject.findMarkdownFiles(repoRoot, gitCommand);
    } catch (failure) {
        error = failure.message;
    }
    return { indexReads, error };
}

function assertLegacyReadbackRejected(outcome) {
    assert.equal(outcome.indexReads, 0, 'Legacy confirmation must stop before the index.');
    assert.equal(typeof outcome.error, 'string', 'Legacy confirmation must fail discovery.');
    assert.match(outcome.error, /core\.useBuiltinFSMonitor/);
}

test('legacy monitor suppression preserves enabled and disabled owned configurations', async () => {
    for (const ambientEnabled of [true, false]) {
        assert.equal(await legacyMonitorActivations(linter, ambientEnabled), 0,
            'Command-scoped suppression must prevent modeled legacy activation.');
    }
});

test('legacy monitor confirmation stops discovery before the index on each version path', async () => {
    for (const version of [
        'git version 2.35.1.windows.2', 'git version 2.36.0', 'git version 2.36.0.windows.1'
    ]) {
        for (const readback of ['', 'true\0', 'false', 'false\0extra']) {
            assertLegacyReadbackRejected(await legacyReadbackOutcome(linter, version, readback));
        }
    }
});

test('removing legacy monitor suppression or confirmation is detected', (t) => {
    const suppression = createMutant(t,
        "            ['core.useBuiltinFSMonitor', 'false']", '', 'legacy-suppression');
    const positive = [
        "const assert = require('node:assert/strict');",
        "const path = require('node:path');",
        'const subject = require(process.argv[1]);',
        "const repoRoot = path.resolve('legacy-monitor-fixture');",
        legacyMonitorActivations.toString(),
        '(async () => {',
        '    const activations = await legacyMonitorActivations(subject, true);',
        '    console.log(JSON.stringify({ activations }));',
        "    assert.equal(activations, 0, 'Legacy suppression must prevent activation.');",
        '})().catch((error) => { console.error(error); process.exitCode = 1; });'
    ].join('\n');
    const suppressionResult = runMutant(suppression, positive);
    assertMutantDetected(suppressionResult, 'legacy-suppression');
    assert.match(suppressionResult.stderr, /Legacy suppression must prevent activation/);
    assert.equal(JSON.parse(suppressionResult.stdout).activations, 1);

    const confirmation = createMutant(t,
        'if (!configured.equals(Buffer.from(`${expectedValue}\\0`)))', 'if (false)', 'legacy-confirmation');
    const negative = [
        "const assert = require('node:assert/strict');",
        "const path = require('node:path');",
        'const subject = require(process.argv[1]);',
        "const repoRoot = path.resolve('legacy-monitor-fixture');",
        legacyReadbackOutcome.toString(),
        assertLegacyReadbackRejected.toString(),
        '(async () => {',
        "    const outcome = await legacyReadbackOutcome(subject, 'git version 2.35.1.windows.2', 'true\\0');",
        '    console.log(JSON.stringify(outcome));',
        '    assertLegacyReadbackRejected(outcome);',
        '})().catch((error) => { console.error(error); process.exitCode = 1; });'
    ].join('\n');
    const confirmationResult = runMutant(confirmation, negative);
    assertMutantDetected(confirmationResult, 'legacy-confirmation');
    assert.match(confirmationResult.stderr, /Legacy confirmation must stop before the index/);
    assert.deepEqual(JSON.parse(confirmationResult.stdout), { indexReads: 1, error: null });
});

test('older Git discovery stops before the index when its fsmonitor override is unconfirmed', async () => {
    const commands = [];
    const gitCommand = async (_command, args) => {
        commands.push(args);
        return { stdout: Buffer.from(args[0] === '--version' ? 'git version 2.34.1\n' : '') };
    };
    await assert.rejects(
        linter.findMarkdownFiles(repoRoot, gitCommand),
        /did not confirm the command-scoped fsmonitor setting/
    );
    assert.deepEqual(commands, [
        ['--version'],
        ['-c', 'core.fsmonitor=', '-c', 'core.useBuiltinFSMonitor=false', 'config', '-z', '--get', 'core.fsmonitor']
    ]);
});

test('older Git discovery uses the confirmed empty fsmonitor override for its index read', async () => {
    const commands = [];
    const gitCommand = async (_command, args) => {
        commands.push(args);
        if (args[0] === '--version') {
            return { stdout: Buffer.from('git version 2.34.1\n') };
        }
        if (args[4] === 'config') {
            return { stdout: Buffer.from(args.at(-1) === 'core.fsmonitor' ? '\0' : 'false\0') };
        }
        return { stdout: Buffer.alloc(0) };
    };
    assert.deepEqual(await linter.findMarkdownFiles(repoRoot, gitCommand), []);
    assert.deepEqual(commands.map((args) => args.slice(0, 10)), [
        ['--version'],
        ['-c', 'core.fsmonitor=', '-c', 'core.useBuiltinFSMonitor=false', 'config', '-z', '--get', 'core.fsmonitor'],
        ['-c', 'core.fsmonitor=', '-c', 'core.useBuiltinFSMonitor=false', 'config', '-z', '--get', 'core.useBuiltinFSMonitor'],
        ['-c', 'core.fsmonitor=', '-c', 'core.useBuiltinFSMonitor=false', 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--']
    ]);
});

test('read-failure mutant restoring the swallowed result is detected', (t) => {
    const mutant = createMutant(
        t,
        /throw new Error\(\s*`Could not read Markdown input \$\{safeInputPath\}: \$\{error\.message\}`,\s*\{ cause: error \}\s*\);/,
        'return [];',
        'swallowed-read'
    );
    const script = [
        "const assert = require('assert/strict');",
        "const path = require('path');",
        'const subject = require(process.argv[1]);',
        "const root = path.resolve('root');",
        "const input = path.join(root, 'unreadable.md');",
        'const fileSystem = {',
        '  lstatSync: () => ({ isFile: () => true, isSymbolicLink: () => false }),',
        '  realpathSync: (target) => path.resolve(target),',
        "  readFileSync: () => { const error = new Error('synthetic'); error.code = 'EACCES'; throw error; }",
        '};',
        'assert.throws(() => subject.extractMarkdownFences(input, root, fileSystem), /Could not read/);'
    ].join('\n');
    assertMutantDetected(runMutant(mutant, script), 'swallowed read failure');
});

test('symlink-guard removal mutant is detected independently', (t) => {
    const mutant = createMutant(
        t,
        'inputMetadata.isSymbolicLink() || !inputMetadata.isFile()',
        '!inputMetadata.isFile()',
        'symlink-guard'
    );
    const script = [
        "const assert = require('assert/strict');",
        "const path = require('path');",
        'const subject = require(process.argv[1]);',
        "const root = path.resolve('root');",
        "const input = path.join(root, 'linked.md');",
        'let reads = 0;',
        'const fileSystem = {',
        '  lstatSync: () => ({ isFile: () => true, isSymbolicLink: () => true }),',
        '  realpathSync: (target) => path.resolve(target),',
        "  readFileSync: () => { reads += 1; return ''; }",
        '};',
        'assert.throws(() => subject.extractMarkdownFences(input, root, fileSystem), /non-symlink/);',
        "assert.equal(reads, 0, 'Rejected symlink reached a content read.');"
    ].join('\n');
    assertMutantDetected(runMutant(mutant, script), 'symlink guard removal');
});

test('containment-guard removal mutant is detected independently', (t) => {
    const mutant = createMutant(
        t,
        /if \(relativeInputPath === '\.\.' \|\|\s*relativeInputPath\.startsWith\(`\.\.\$\{path\.sep\}`\) \|\|\s*path\.isAbsolute\(relativeInputPath\)\) \{/,
        'if (false) {',
        'containment-guard'
    );
    const script = [
        "const assert = require('assert/strict');",
        "const path = require('path');",
        'const subject = require(process.argv[1]);',
        "const root = path.resolve('root');",
        "const input = path.join(root, 'candidate.md');",
        "const outside = path.resolve('outside', 'candidate.md');",
        'let reads = 0;',
        'const fileSystem = {',
        '  lstatSync: () => ({ isFile: () => true, isSymbolicLink: () => false }),',
        '  realpathSync: (target) => path.resolve(target) === root ? root : outside,',
        "  readFileSync: () => { reads += 1; return ''; }",
        '};',
        'assert.throws(() => subject.extractMarkdownFences(input, root, fileSystem), /outside/);',
        "assert.equal(reads, 0, 'Rejected outside input reached a content read.');"
    ].join('\n');
    assertMutantDetected(runMutant(mutant, script), 'containment guard removal');
});

test('hidden-file discovery mutant is detected independently', (t) => {
    const root = makeTempDir(t);
    initGitRepository(root);
    writeFile(root, '.github/instructions/hidden.md', '# Hidden\n');
    const mutant = createMutant(t, "'node_modules', '.git'", "'node_modules', '.git', '.github'", 'hidden-discovery');
    const script = [
        "const assert = require('assert/strict');",
        "const path = require('path');",
        'const subject = require(process.argv[1]);',
        'subject.findMarkdownFiles(process.argv[2]).then((files) => {',
        "  assert(files.some((file) => path.basename(file) === 'hidden.md'));",
        '}).catch((error) => { console.error(error); process.exitCode = 1; });'
    ].join('\n');
    assertMutantDetected(runMutant(mutant, script, [root]), 'hidden-file discovery');
});

test('mdc discovery mutant is detected independently', (t) => {
    const root = makeTempDir(t);
    initGitRepository(root);
    writeFile(root, 'rules/example.mdc', '# Rule\n');
    const mutant = createMutant(t, "'*.md', '*.mdc'", "'*.md'", 'mdc-discovery');
    const script = [
        "const assert = require('assert/strict');",
        "const path = require('path');",
        'const subject = require(process.argv[1]);',
        'subject.findMarkdownFiles(process.argv[2]).then((files) => {',
        "  assert(files.some((file) => path.extname(file) === '.mdc'));",
        '}).catch((error) => { console.error(error); process.exitCode = 1; });'
    ].join('\n');
    assertMutantDetected(runMutant(mutant, script, [root]), 'mdc discovery');
});

test('Git ignore-rule mutant is detected independently', (t) => {
    const root = makeTempDir(t);
    initGitRepository(root);
    writeFile(root, '.gitignore', 'ignored.md\n');
    writeFile(root, 'ignored.md', '# Ignored\n');
    writeFile(root, 'visible.md', '# Visible\n');
    const mutant = createMutant(
        t,
        "'--exclude-standard', ",
        '',
        'git-ignore'
    );
    const script = [
        "const assert = require('assert/strict');",
        "const path = require('path');",
        'const subject = require(process.argv[1]);',
        'subject.findMarkdownFiles(process.argv[2]).then((files) => {',
        "  const relative = files.map((file) => path.relative(process.argv[2], file).split(path.sep).join('/'));",
        "  assert.deepEqual(relative.sort(), ['visible.md']);",
        '}).catch((error) => { console.error(error); process.exitCode = 1; });'
    ].join('\n');
    assertMutantDetected(runMutant(mutant, script, [root]), 'Git ignore rules');
});
