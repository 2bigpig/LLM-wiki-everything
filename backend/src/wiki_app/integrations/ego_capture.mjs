const output = value => console.log("EVERYTHING_EGO " + JSON.stringify(value))
const delay = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds))
const visibleDocument = "Document"

async function relay(options) {
  const { spawn } = await import("node:child_process")
  const { createInterface } = await import("node:readline")
  const env = { ...process.env, PYTHONPATH: options.modulePath, PYTHONUTF8: "1" }
  if (options.configPath) env.WIKI_CONFIG_FILE = options.configPath
  else delete env.WIKI_CONFIG_FILE
  const worker = spawn(options.python, ["-m", "wiki_app.integrations.ego_session"], {
    env, stdio: ["pipe", "pipe", "ignore"], windowsHide: true,
  })
  const lines = createInterface({ input: worker.stdout })
  let id = 0
  const waiting = new Map()
  function fail() {
    for (const resolve of waiting.values()) resolve({ error: "网页读取传输未完成。", code: "browser_failed" })
    waiting.clear()
  }
  worker.on("error", fail)
  worker.on("exit", fail)
  worker.stdin.on("error", fail)
  lines.on("line", line => {
    const result = JSON.parse(line)
    waiting.get(result.id)?.(result.value)
    waiting.delete(result.id)
  })
  return {
    send(value) {
      if (worker.exitCode !== null || worker.stdin.destroyed) return Promise.resolve({ error: "网页读取传输已结束。", code: "browser_failed" })
      const requestId = ++id
      return new Promise(resolve => {
        waiting.set(requestId, resolve)
        worker.stdin.write(JSON.stringify({ id: requestId, ...value }) + "\n")
      })
    },
    close() {
      worker.kill()
      lines.close()
    },
  }
}

function douyinId(value) {
  const url = new URL(value)
  if (!["www.douyin.com", "www.iesdouyin.com", "douyin.com"].includes(url.hostname)) return null
  return url.pathname.match(/^\/(?:video|note)\/(\d+)/)?.[1] || url.searchParams.get("modal_id")
}

function readDetail(url, response, mainUrl) {
  const target = new URL(url)
  const id = douyinId(mainUrl)
  if (!id || response.status !== 200 ||
      !["www.douyin.com", "www.iesdouyin.com"].includes(target.hostname) ||
      target.pathname !== "/aweme/v1/web/aweme/detail/" ||
      target.searchParams.get("aweme_id") !== id) return null
  try {
    const row = JSON.parse(Buffer.from(response.body, "base64")).aweme_detail
    if (String(row?.aweme_id) !== id) return null
    const address = data => {
      const values = data?.url_list || data?.urlList
      return Array.isArray(values) ? { url_list: values.filter(value => typeof value === "string").slice(0, 1) } : undefined
    }
    return {
      aweme_id: id, desc: row.desc, create_time: row.create_time,
      author: { nickname: row.author?.nickname },
      video: {
        play_addr: address(row.video?.play_addr || row.video?.playAddr),
        download_addr: address(row.video?.download_addr),
      },
      images: Array.isArray(row.images) ? row.images.slice(0, 20).map(address).filter(Boolean) : [],
    }
  } catch {
    return null
  }
}

async function inspect(page, options, transport) {
  const deadline = Date.now() + options.timeout
  const target = new URL(options.url)
  const { frameTree } = await page.cdp("Page.getFrameTree")
  const rootFrame = frameTree.frame.id
  let mainUrl = options.url
  let mainError = null
  let detail = null
  let redirectCount = 0
  let readyAt = 0
  let nextMediaCheck = 0
  let loaderId = null
  let committedUrl = null
  const pending = new Set()
  const cdp = (method, params) => page.cdp(method, params, { timeout: Math.max(1, Math.min(3000, deadline - Date.now())) })

  await cdp("Page.enable")
  await cdp("Page.setLifecycleEventsEnabled", { enabled: true })
  await cdp("Network.enable")
  await cdp("Network.setBypassServiceWorker", { bypass: true })
  await cdp("Network.setCacheDisabled", { cacheDisabled: true })
  await cdp("Network.setBlockedURLs", { urls: ["ws://*", "wss://*", "file://*", "ftp://*"] })
  await cdp("Page.addScriptToEvaluateOnNewDocument", { source: `
    window.open = () => null;
    window.WebSocket = window.WebTransport = window.RTCPeerConnection = window.webkitRTCPeerConnection = undefined;
    HTMLMediaElement.prototype.play = function () { this.muted = true; return Promise.resolve(); };
  ` })
  await cdp("Fetch.enable", { patterns: [{ urlPattern: "*", requestStage: "Request" }] })

  async function forward(event) {
    const { frameId, resourceType, requestId, request, redirectedRequestId } = event
    const top = frameId === rootFrame && resourceType === visibleDocument
    const reject = () => cdp("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" })
    const url = new URL(request.url)
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password ||
        !["GET", "HEAD", "POST"].includes(request.method) ||
        (resourceType === visibleDocument && !top) || ["Media", "WebSocket"].includes(resourceType)) {
      await reject()
      return
    }
    if (top && redirectedRequestId && ++redirectCount > options.maxRedirects) {
      mainError = { error: "网页重定向次数过多。", code: "fetch_failed" }
      await reject()
      return
    }
    if (top) mainUrl = request.url

    const headers = { ...request.headers }
    // 有些 Chromium 版本在拦截阶段隐藏 Cookie。只对原始站点同源请求补齐，
    // 跨站请求沿用浏览器已选择的头，避免代替浏览器扩大登录凭据的范围。
    if (url.origin === target.origin && !Object.keys(headers).some(name => name.toLowerCase() === "cookie")) {
      const { cookies } = await cdp("Network.getCookies", { urls: [request.url] })
      const scoped = cookies.filter(cookie => !cookie.partitionKey && !cookie.partitionKeyOpaque)
      if (scoped.length) headers.Cookie = scoped.map(cookie => cookie.name + "=" + cookie.value).join("; ")
    }
    let body = request.postData
    if (request.hasPostData && body === undefined && event.networkId) {
      const data = await cdp("Network.getRequestPostData", { requestId: event.networkId })
      body = data.postData
    }
    const response = await transport.send({
      url: request.url, method: request.method, headers, body,
    })
    if (response.error) {
      if (top) mainError = response
      await reject()
      return
    }
    detail = readDetail(request.url, response, mainUrl) || detail
    if (top) {
      response.headers.push({ name: "Content-Security-Policy",
        value: "frame-src 'none'; worker-src 'none'; object-src 'none'; form-action 'none'; frame-ancestors 'none'" })
    }
    await cdp("Fetch.fulfillRequest", {
      requestId, responseCode: response.status, responseHeaders: response.headers, body: response.body,
    })
  }

  // goto/Page.navigate 会等导航完成，届时 Fetch 事件尚未获准。先在空白页排队导航，
  // 再在本轮轮询拦截事件，所有主页面、资源、跳转均由 transport 处理。
  await page.events()
  await page.evaluate(url => { setTimeout(() => location.assign(url), 50) }, options.url)
  while (Date.now() < deadline - 2000) {
    for (const event of await page.events()) {
      if (event.method === "Page.frameNavigated" && event.params.frame.id === rootFrame) {
        loaderId = event.params.frame.loaderId
        committedUrl = event.params.frame.url
        readyAt = 0
      }
      if (event.method === "Page.lifecycleEvent" && event.params.frameId === rootFrame &&
          event.params.loaderId === loaderId && event.params.name === "DOMContentLoaded" &&
          /^https?:/.test(committedUrl || "")) readyAt = Date.now()
      if (event.method !== "Fetch.requestPaused") continue
      const requestId = event.params.requestId
      const job = forward(event.params).catch(() => {
        if (event.params.resourceType === visibleDocument && event.params.frameId === rootFrame)
          mainError = { error: "Ego Lite 未能读取页面，请检查网页与登录状态。", code: "browser_failed" }
        return cdp("Fetch.failRequest", { requestId, errorReason: "Failed" }).catch(() => {})
      }).finally(() => pending.delete(job))
      pending.add(job)
      if (pending.size >= 8) await Promise.race(pending)
    }
    if (mainError) return mainError
    // 导航还没提交时不能 evaluate，否则 SDK 会等当前导航，阻塞待处理的请求。
    if (readyAt && committedUrl === mainUrl) {
      if (!douyinId(committedUrl) && Date.now() - readyAt >= 1500) break
      if (detail) break
      if (douyinId(committedUrl) && Date.now() - readyAt >= options.readyTimeout && Date.now() >= nextMediaCheck) {
        nextMediaCheck = Date.now() + 1000
        const hasMedia = await page.evaluate(() => [...document.querySelectorAll("video")]
          .some(element => /^https?:/.test(element.currentSrc || element.src)))
        if (hasMedia) break
      }
    }
    await delay(45)
  }
  if (!readyAt || committedUrl !== mainUrl) return { error: "Ego Lite 未在时限内加载页面。", code: "browser_timeout" }
  const pageState = await page.evaluate(({ maxBytes, maxMedia }) => ({
    url: location.href,
    html: document.documentElement.outerHTML.slice(0, maxBytes + 1),
    media: [...document.querySelectorAll("main video, article video, main audio, article audio, video")]
      .slice(0, maxMedia).map(element => element.currentSrc || element.src).filter(Boolean),
    userAgent: navigator.userAgent,
  }), options)
  const documents = detail?.aweme_id === douyinId(pageState.url) ? [detail] : []
  const result = await transport.send({ action: "parse", url: pageState.url, html: pageState.html, documents })
  if (result.error) return result
  if (result.blocked) return { error: "网页要求登录、验证码或账号确认，请在 Ego Lite 处理后重试。", code: "browser_action_required" }
  if (!result.media.length) result.media = pageState.media.filter(url => /^https?:\/\//.test(url))
  if (douyinId(result.url) && !result.text && !result.media.length && !result.images.length) {
    return { error: "Ego Lite 已加载该视频页面，未取得正文或媒体。请检查站点登录状态后重试。", code: "browser_no_content" }
  }
  const { cookies } = await page.cdp("Network.getCookies", { urls: [
    result.url, ...result.media, ...result.images, ...result.subtitles,
  ] }, { timeout: 3000 })
  return { ...result, _cookies: cookies.filter(cookie => !cookie.partitionKey && !cookie.partitionKeyOpaque),
    _user_agent: pageState.userAgent }
}

export async function capture(options) {
  const { writeFile } = await import("node:fs/promises")
  const task = await taskSpace(options.name)
  await writeFile(options.marker, String(task.spaceId), "utf8")
  let transport
  let result
  try {
    transport = await relay(options)
    result = await inspect(task.page("p1"), options, transport)
  } catch {
    result = { error: "Ego Lite 页面读取未完成，请检查浏览器和登录状态。", code: "browser_failed" }
  } finally {
    transport?.close()
    const instance = (await listTaskSpaces()).find(space => space.id === task.spaceId && space.name === options.name)
    if (instance?.ownership === "agent") await task.finish({ keep: [] })
  }
  output(result)
}
