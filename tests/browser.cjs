/** UI verification in a disposable browser context. Pass --paid for actual DeepSeek turns. */
const { chromium } = require('playwright')
const { mkdirSync } = require('node:fs')
const { join } = require('node:path')
const assert = require('node:assert/strict')
const dir = process.env.SCREEN_DIR || 'test-results'
const url = process.env.MINI_AGENT_URL || 'http://127.0.0.1:8787'
const live = process.argv.includes('--paid')
const button = (page, name) => page.getByRole('button', { name, exact: true })
const pause = (ms) => new Promise((r) => setTimeout(r, ms))
async function main() {
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.BROWSER_BIN || undefined,
  })
  const context = await browser.newContext({ locale: 'zh-CN', viewport: { width: 1440, height: 900 } })
  const errors = []
  const watch = (page) => {
    page.on('pageerror', (err) => errors.push(err.message))
    page.on('console', (msg) => {
      if (msg.type() === 'error') errors.push(msg.text().slice(0, 180))
    })
    page.setDefaultTimeout(10000)
  }
  const page = await context.newPage()
  watch(page)
  const seen = new Set()
  async function first(p) {
    await p.goto(url, { waitUntil: 'networkidle' })
    await p.locator('.welcome').waitFor()
    await p.locator(live ? '.model:not(.inactive)' : '.model').waitFor()
  }
  async function send(p, prompt) {
    const composer = p.getByLabel('消息', { exact: true })
    const n = await p.locator('.turn').count()
    await composer.fill(prompt)
    await button(p, '发送').click()
    await p.waitForFunction((count) => document.querySelectorAll('.turn').length > count, n)
    seen.add(p.url().split('#')[1])
    await p.locator('.turn').last().locator('.reply-actions').waitFor({ timeout: 180000 })
    assert.equal(await p.locator('.turn').last().locator('.problem').count(), 0)
    return await p.locator('.turn').last().locator('.markdown').innerText()
  }
  try {
    await first(page)
    const editor = page.getByLabel('消息', { exact: true })
    assert.equal(await page.locator('.composer button').count(), 1)
    assert(await button(page, '发送').isDisabled())
    for (const [width, height] of [
      [1440, 900],
      [1280, 720],
      [390, 844],
      [320, 640],
    ]) {
      await page.setViewportSize({ width, height })
      await pause(260)
      assert(await editor.isVisible())
      assert(await button(page, '发送').isVisible())
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
    }
    await button(page, '切换工作台').click()
    await page.locator('.workbench').waitFor()
    await button(page, '关闭工作台').click()
    await button(page, '对话列表').click()
    await button(page, '收起对话列表').click()
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.locator('.suggestions button').nth(1).click()
    assert.match(await editor.inputValue(), /项目备忘\.txt.*周报/)
    await editor.fill('第一行')
    await editor.press('Shift+Enter')
    await page.keyboard.insertText('第二行')
    assert.equal(await editor.inputValue(), '第一行\n第二行')
    assert.equal(await page.locator('.turn').count(), 0)
    await page.locator('.create-chat').click()
    const task = page.getByLabel('添加待办')
    await page.getByTitle('设置日期').click()
    await page.getByLabel('待办时间').fill('2027-08-01T10:15')
    await task.fill('界面待办一')
    await task.press('Enter')
    await page.locator('.task-text').first().waitFor()
    seen.add(page.url().split('#')[1])
    await page.getByRole('checkbox').click()
    await page.locator('.todo-item.done').waitFor()
    await page.getByTitle('编辑待办').click()
    await page.getByLabel('修改标题').fill('前端手动添加')
    await page.getByLabel('修改日期').fill('2027-09-03T15:00')
    await button(page, '保存').click()
    await page.getByText('前端手动添加', { exact: true }).waitFor()
    await page.reload()
    await page.getByText('前端手动添加', { exact: true }).waitFor()
    assert.match(await page.locator('.task-text small').innerText(), /15:00/)
    await page.getByTitle('对话选项').first().click()
    await button(page, '重命名').click()
    await page.getByLabel('对话标题').fill('浏览器验收 A')
    await button(page, '保存').click()
    await page.getByRole('heading', { name: '浏览器验收 A' }).waitFor()
    await page.getByTitle('删除待办').click()
    await button(page, '确认删除').click()
    await page.getByText('还没有待办').waitFor()
    await page.getByLabel('搜索对话').fill('不存在的对话ABC')
    await page.getByText('没有匹配的对话').waitFor()
    await page.getByLabel('搜索对话').clear()
    console.log('PASS viewport checks, composer, shortcuts, todo CRUD, reload, rename, filter')
    if (live) {
      const second = await context.newPage()
      watch(second)
      await first(second)
      const [a, b] = await Promise.all([
        send(
          page,
          '请读本地《项目备忘.txt》并调用计算器算出扣除场地和餐费的预算余额。再新建待办“核对海棠预算”。简短回答。',
        ),
        send(second, '请记住我的项目代号是银河6402，添加一条待办“编写银河周报”。'),
      ])
      assert.match(a.replace(/,/g, ''), /1680/)
      assert(!a.includes('银河') && !b.includes('海棠'))
      assert.notEqual(page.url(), second.url())
      await page.locator('.task-text').filter({ hasText: '海棠' }).waitFor()
      await second.locator('.task-text').filter({ hasText: '银河' }).waitFor()
      assert(!(await second.locator('.task-text').filter({ hasText: '海棠' }).count()))
      await page.locator('.tool-row').first().click()
      await page
        .locator('.timeline-item')
        .filter({ hasText: '1680' })
        .getByText('计算器', { exact: true })
        .first()
        .click()
      await page.locator('.timeline-item[open] pre').first().waitFor()
      assert.match(await page.locator('.timeline-item[open]').first().innerText(), /1680/)
      await button(page, '记忆').click()
      await page.getByLabel('检索记忆').fill('还剩多少钱')
      await page.getByTitle('搜索记忆').click()
      await page.locator('.hit').first().waitFor()
      await page.getByTitle('按日期检索').click()
      await page.locator('.dates input').first().fill('2000-01-01')
      await page.locator('.dates input').last().fill('2000-01-02')
      await page.getByTitle('搜索记忆').click()
      await page.getByText('没找到匹配的记忆。').waitFor()
      await page.getByTitle('按日期检索').click()
      await page.getByTitle('搜索记忆').click()
      await page.locator('.hit .textbtn').first().click()
      await page.locator('.turn.located').first().waitFor()
      await second.reload()
      await second.locator('.turn').waitFor()
      assert.match(await send(second, '我之前说项目代号是什么？'), /银河6402/)
      await send(page, '刚才那条待办改到明天下午三点。')
      await button(page, '待办').click()
      await page.locator('.task-text small').filter({ hasText: '15:00' }).waitFor()
      await page.setViewportSize({ width: 390, height: 844 })
      await button(page, '切换工作台').click()
      await button(page, '关闭工作台').click()
      await page.setViewportSize({ width: 1440, height: 900 })
      await second.close()
      await page.locator('textarea').fill('请分二十个条目讲解检索增强生成，每条给出一段说明。')
      await button(page, '发送').click()
      await button(page, '停止任务').click()
      await page.locator('.turn').last().locator('.problem').filter({ hasText: '停止' }).waitFor()
      await page.reload()
      await page.locator('.turn').last().locator('.problem').filter({ hasText: '停止' }).waitFor()
      console.log('PASS cancellation and persistence after reload')
      console.log('PASS live two-tab isolation, tools, follow-ups, recall, traces, responsive chat')
    }
    await page.locator('.session-row.selected .more').click()
    await button(page, '删除对话').click()
    await button(page, '确认删除').click()
    await page.waitForFunction(() => !location.hash)
    assert.deepEqual(errors, [])
    console.log('PASS delete thread and zero browser errors')
  } catch (e) {
    mkdirSync(dir, { recursive: true })
    await page.screenshot({ path: join(dir, 'failure.png') }).catch(() => {})
    if (errors.length) console.error(errors.slice(0, 5))
    throw e
  } finally {
    for (const sid of seen) {
      if (sid && /^[0-9a-f]{32}$/.test(sid)) {
        const response = await context.request.get(url + '/api/sessions/' + sid)
        if (response.ok()) await context.request.delete(url + '/api/sessions/' + sid)
      }
    }
    await browser.close()
  }
}
main().catch((err) => {
  console.error(err)
  process.exitCode = 1
})
