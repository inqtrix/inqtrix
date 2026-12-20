import assert from 'node:assert/strict'
import { chmodSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { describe, test } from 'node:test'

import { stackComposeCallCheck } from './preflight.ts'
import { stackComposeCall } from './provider-recovery-fixture.ts'
import { createRunContext } from './run-context.ts'

describe('Compose call of the provider recovery fixture', () => {
  test('takes the run environment\'s own call, which gets only the Compose arguments', () => {
    assert.deepEqual(stackComposeCall({
      INQTRIX_E2E_STACK_COMPOSE: '/opt/stack/compose.sh',
      INQTRIX_E2E_STACK_CONFIG_FILE: 'config.env',
      INQTRIX_E2E_STACK_SECRETS_FILE: 'secrets.env',
    }), { base: [], command: '/opt/stack/compose.sh' })
  })

  test('without an own call runs Podman Compose on the stack file with both environment files', () => {
    assert.deepEqual(stackComposeCall({
      INQTRIX_E2E_STACK_CONFIG_FILE: 'config.env',
      INQTRIX_E2E_STACK_SECRETS_FILE: 'secrets.env',
    }), {
      base: ['compose', '-f', 'deploy/compose/compose.stack.yaml', '--env-file', 'secrets.env', '--env-file', 'config.env'],
      command: 'podman',
    })
  })

  test('without an own call and without both paths it refuses to start', () => {
    assert.throws(
      () => stackComposeCall({ INQTRIX_E2E_STACK_SECRETS_FILE: 'secrets.env' }),
      /own Compose call/,
    )
  })

  test('the preflight takes an own call only when it names an executable file', async () => {
    const repositoryRoot = mkdtempSync(join(tmpdir(), 'inqtrix-compose-call-'))
    try {
      const call = join(repositoryRoot, 'compose.sh')
      writeFileSync(call, '#!/bin/sh\n')
      const context = await createRunContext({
        environment: { INQTRIX_E2E_STACK_COMPOSE: call },
        profile: 'agent-recovery',
        repositoryRoot,
        runId: 'inqv-compose-call-01',
      })
      assert.equal(stackComposeCallCheck(context, 'agent-desk-live').status, 'failed')
      chmodSync(call, 0o755)
      assert.equal(stackComposeCallCheck(context, 'agent-desk-live').status, 'passed')
    } finally {
      rmSync(repositoryRoot, { force: true, recursive: true })
    }
  })
})
