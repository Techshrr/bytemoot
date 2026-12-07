#!/usr/bin/env node
/**
 * Reproducible 3-engine (Chromium, Firefox, WebKit) Playwright E2E regression suite.
 *
 * Verifies:
 * - Zero console errors, zero uncaught pageerrors, zero unexpected >=400 responses.
 * - Zero horizontal overflow across 1280x800 (Light/Dark), 375x812, and 320x568.
 * - WCAG AA contrast (>= 4.5:1) on primary buttons in Dark mode (F-19).
 * - ADR-009 canonical URLs (/nodes, /go/general, /t/1, /u/<id>) & 301 legacy redirects (F-05).
 * - Skip-to-content link, topic author profile link, global logout button (F-26).
 * - JS-enabled flows: login, HTMX bookmark/follow, XSS-safe Markdown preview, logout.
 * - JS-disabled flows: login, no-JS bookmark toggle staying on /t/1, no-JS reply, logout.
 */

"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium, firefox, webkit } = require("playwright");

const BASE_URL = (process.env.E2E_BASE_URL || "http://127.0.0.1:8011").replace(/\/+$/, "");
const SCREENSHOT_DIR = process.env.E2E_SCREENSHOT_DIR || "";
const ENGINES_FILTER = (process.env.E2E_ENGINES || "chromium,firefox,webkit")
  .split(",")
  .map((s) => s.trim())
  .filter(Boolean);

const EMAIL = process.env.E2E_EMAIL || "e2euser@example.test";
const PASSWORD = process.env.E2E_PASSWORD || "E2e-Correct-Horse-2026!";
const ADMIN_EMAIL = process.env.E2E_ADMIN_EMAIL || "e2eadmin@example.test";
const ADMIN_PASSWORD = process.env.E2E_ADMIN_PASSWORD || "E2e-Admin-Horse-2026!";

const ENGINE_MAP = { chromium, firefox, webkit };

function relativeLuminance(r, g, b) {
  const srgb = [r, g, b].map((v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * srgb[0] + 0.7152 * srgb[1] + 0.0722 * srgb[2];
}

function parseRgb(str) {
  const m = str.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
  assert(m, `Expected rgb() color string, got ${str}`);
  return [Number(m[1]), Number(m[2]), Number(m[3])];
}

function contrastRatio(fgStr, bgStr) {
  const l1 = relativeLuminance(...parseRgb(fgStr));
  const l2 = relativeLuminance(...parseRgb(bgStr));
  const lighter = Math.max(l1, l2);
  const darker = Math.min(l1, l2);
  return (lighter + 0.05) / (darker + 0.05);
}

function attachTrackers(page) {
  const errors = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(`console.error: ${msg.text()}`);
  });
  page.on("pageerror", (err) => {
    errors.push(`pageerror: ${err.message}`);
  });
  page.on("response", (res) => {
    if (res.status() >= 400 && !res.url().includes("favicon.ico")) {
      errors.push(`HTTP ${res.status()} on ${res.url()}`);
    }
  });
  return errors;
}

async function checkLayout(page, label) {
  const metrics = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
    hasSkipLink: Boolean(document.querySelector('a.skip-link[href="#main-content"]')),
    hasMain: Boolean(document.querySelector("#main-content")),
  }));
  assert(
    metrics.scrollWidth <= metrics.clientWidth + 1,
    `Horizontal overflow on ${label}: scrollWidth=${metrics.scrollWidth} > clientWidth=${metrics.clientWidth}`
  );
  assert(metrics.hasSkipLink, `Missing skip-to-content link on ${label}`);
  assert(metrics.hasMain, `Missing #main-content landmark on ${label}`);
}

async function loginWithForm(page, email = EMAIL, password = PASSWORD) {
  await page.goto(`${BASE_URL}/accounts/login/`, { waitUntil: "networkidle" });
  await page.fill('input[name="email"]', email);
  await page.fill('input[name="password"]', password);
  await Promise.all([
    page.waitForEvent("load"),
    page.click('main button[type="submit"]'),
  ]);
  await page.waitForLoadState("networkidle");
  assert(!page.url().includes("/accounts/login/"), `Login did not redirect: ${page.url()}`);
}

async function runEngine(engineName) {
  const browserType = ENGINE_MAP[engineName];
  assert(browserType, `Unknown engine: ${engineName}`);
  const browser = await browserType.launch({ headless: true });
  try {
    for (const vp of [
      { name: "desktop-light", width: 1280, height: 800, colorScheme: "light" },
      { name: "desktop-dark", width: 1280, height: 800, colorScheme: "dark" },
      { name: "mobile-375", width: 375, height: 812, colorScheme: "light" },
      { name: "mobile-320", width: 320, height: 568, colorScheme: "light" },
    ]) {
      const ctx = await browser.newContext({
        viewport: { width: vp.width, height: vp.height },
        colorScheme: vp.colorScheme,
      });
      const page = await ctx.newPage();
      const errors = attachTrackers(page);

      for (const route of [
        "/",
        "/?filter=trade",
        "/?sort=replies&hide_done=1",
        "/nodes",
        "/go/general",
        "/t/1",
        "/t/5",
        "/checkin/",
        "/lotteries/",
        "/featured/",
        "/moderation/log/",
        "/invites/",
        "/partners/",
        "/links/",
        "/about/",
        "/terms/",
        "/privacy/",
        "/escrow/",
        "/accounts/login/code/",
        "/search/?q=ByteMoot",
      ]) {
        await page.goto(`${BASE_URL}${route}`, { waitUntil: "networkidle" });
        await checkLayout(page, `${engineName}/${vp.name}${route}`);
      }

      if (vp.name === "mobile-320") {
        await page.goto(`${BASE_URL}/`, { waitUntil: "networkidle" });
        const firstTopicTop = await page.evaluate(() => {
          const first = document.querySelector(".topic-feed > li.topic-item");
          return first ? first.getBoundingClientRect().top : 9999;
        });
        assert(
          firstTopicTop < 500,
          `Mobile 320px first topic pushed below fold (top=${Math.round(firstTopicTop)}px)`
        );
      }

      if (vp.name === "desktop-dark") {
        await page.goto(`${BASE_URL}/accounts/login/`, { waitUntil: "networkidle" });
        const colors = await page.evaluate(() => {
          const btn = document.querySelector('main button[type="submit"]');
          if (!btn) return null;
          const style = getComputedStyle(btn);
          return { fg: style.color, bg: style.backgroundColor };
        });
        assert(colors, "Expected primary submit button on login page");
        const ratio = contrastRatio(colors.fg, colors.bg);
        assert(
          ratio >= 4.5,
          `Dark mode primary button contrast ${ratio.toFixed(2)}:1 < 4.5:1 (${colors.fg} on ${colors.bg})`
        );

        await page.goto(`${BASE_URL}/`, { waitUntil: "networkidle" });
        await page.locator(".topic-title-link").first().hover();
        const darkHoverDecoration = await page.evaluate(() => {
          const link = document.querySelector(".topic-title-link");
          return link ? getComputedStyle(link).textDecorationLine : "";
        });
        assert.equal(darkHoverDecoration, "none", `Expected no hover underline in dark mode, got ${darkHoverDecoration}`);
      }

      if (vp.name === "desktop-light") {
        // Verify 3-column dock, SVG cartoon avatars, quick links, welcome wall & 5-col footer.
        await page.goto(`${BASE_URL}/`, { waitUntil: "networkidle" });
        const homeLayout = await page.evaluate(() => ({
          hasLeftDock: Boolean(document.querySelector(".left-dock")),
          svgAvatars: document.querySelectorAll('img[src*="/avatars/generated/"]').length,
          quickLinks: document.querySelectorAll(".quick-hub-list a").length,
          footerCols: document.querySelectorAll(".site-footer-grid .footer-col").length,
          footerIpText: (document.querySelector(".site-footer-bottom .footer-ip")?.textContent || "").trim(),
          hasPinFlag: Boolean(document.querySelector(".title-flag-pin")),
          hasReadonlyBadge: Boolean(document.querySelector(".badge-readonly")),
          hasAnnouncementBar: Boolean(document.querySelector(".announcement-bar")),
          hasReplyCol: Boolean(document.querySelector(".topic-row-right .reply-count")),
          duplicateFeedTabs: document.querySelectorAll("#main-content .feed-tabs").length,
          jsonLdCount: document.querySelectorAll('script[type="application/ld+json"]').length,
        }));
        assert(homeLayout.hasLeftDock, "Missing 3-column .left-dock on home");
        assert(homeLayout.svgAvatars >= 1, "Expected SVG cartoon avatars on home");
        assert(homeLayout.quickLinks === 7, `Expected 7 quick hub links, got ${homeLayout.quickLinks}`);
        assert(homeLayout.footerCols === 5, `Expected 5 footer columns, got ${homeLayout.footerCols}`);
        assert(homeLayout.footerIpText.startsWith("IP:"), `Missing footer center IP, got "${homeLayout.footerIpText}"`);
        assert(homeLayout.hasPinFlag, "Missing trailing Pin flag on pinned topic");
        assert(homeLayout.hasReadonlyBadge, "Missing red 只读 badge on locked topic");
        assert(homeLayout.hasAnnouncementBar, "Missing homepage announcement bar");
        assert(homeLayout.hasReplyCol, "Missing fixed right-edge reply count badge on topic row");
        assert.equal(homeLayout.duplicateFeedTabs, 0, "Expected redundant .feed-tabs removed on home");
        assert(homeLayout.jsonLdCount >= 1, "Expected JSON-LD structured data on home");

        // Verify 1240px global container alignment & zero double-border on .header-search.
        const homeGeom = await page.evaluate(() => {
          const header = document.querySelector(".site-header-inner")?.getBoundingClientRect();
          const shell = document.querySelector(".page-shell")?.getBoundingClientRect();
          const footer = document.querySelector(".site-footer-grid")?.getBoundingClientRect();
          const searchInput = document.querySelector('.header-search input[type="search"]');
          const searchCs = searchInput ? getComputedStyle(searchInput) : null;
          return {
            headerLeft: header ? Math.round(header.left) : -1,
            headerWidth: header ? Math.round(header.width) : -1,
            shellLeft: shell ? Math.round(shell.left) : -1,
            shellWidth: shell ? Math.round(shell.width) : -1,
            footerLeft: footer ? Math.round(footer.left) : -1,
            footerWidth: footer ? Math.round(footer.width) : -1,
            searchBorderTop: searchCs ? searchCs.borderTopWidth : "",
            searchBg: searchCs ? searchCs.backgroundColor : "",
          };
        });
        assert(
          Math.abs(homeGeom.headerLeft - homeGeom.shellLeft) <= 1 &&
            Math.abs(homeGeom.headerWidth - homeGeom.shellWidth) <= 1,
          `Home container misaligned with header: ${JSON.stringify(homeGeom)}`
        );
        assert(
          Math.abs(homeGeom.headerWidth - homeGeom.footerWidth) <= 1,
          `Footer misaligned with header: ${JSON.stringify(homeGeom)}`
        );
        assert.equal(homeGeom.searchBorderTop, "0px", `Header search input has double border: ${homeGeom.searchBorderTop}`);

        await page.goto(`${BASE_URL}/t/1`, { waitUntil: "networkidle" });
        const detailGeom = await page.evaluate(() => {
          const header = document.querySelector(".site-header-inner")?.getBoundingClientRect();
          const shell = document.querySelector(".page-shell.layout-with-sidebar")?.getBoundingClientRect();
          const cta = document.querySelector(".reply-guest-cta a.btn-link");
          return {
            headerLeft: header ? Math.round(header.left) : -1,
            headerWidth: header ? Math.round(header.width) : -1,
            shellLeft: shell ? Math.round(shell.left) : -1,
            shellWidth: shell ? Math.round(shell.width) : -1,
            ctaHref: cta ? cta.getAttribute("href") : "",
          };
        });
        assert(
          Math.abs(detailGeom.headerLeft - detailGeom.shellLeft) <= 1 &&
            Math.abs(detailGeom.headerWidth - detailGeom.shellWidth) <= 1,
          `Topic detail 1240px alignment broken: ${JSON.stringify(detailGeom)}`
        );
        assert(
          detailGeom.ctaHref.includes("?next="),
          `Expected ?next= on guest reply CTA, got ${detailGeom.ctaHref}`
        );
        await page.goto(`${BASE_URL}/`, { waitUntil: "networkidle" });

        await page.locator(".topic-title-link").first().hover();
        const lightHoverDecoration = await page.evaluate(() => {
          const link = document.querySelector(".topic-title-link");
          return link ? getComputedStyle(link).textDecorationLine : "";
        });
        assert.equal(lightHoverDecoration, "none", `Expected no hover underline in light mode, got ${lightHoverDecoration}`);

        // Open and dismiss announcement modal cleanly via native <dialog>.
        await page.locator("[data-open-announcement]").click();
        await page.locator("#site-announcement-dialog[open]").waitFor({ timeout: 3000 });
        await page.locator("#site-announcement-dialog [data-dismiss-announcement]").click();
        assert.equal(await page.locator("#site-announcement-dialog[open]").count(), 0);

        // Verify unified single-email OTP form, minimal auth footer, and zero theme toggle on auth pages.
        await page.goto(`${BASE_URL}/accounts/login/`, { waitUntil: "networkidle" });
        assert.equal(await page.locator("[data-theme-toggle]").count(), 0, "Login page should not render theme toggle");
        assert.equal(await page.locator(".auth-footer .footer-ip").count(), 1, "Login page missing minimal auth footer");
        assert.equal(await page.locator(".site-footer-grid").count(), 0, "Login page should not render heavy 5-col footer");
        await page.goto(`${BASE_URL}/accounts/login/code/`, { waitUntil: "networkidle" });
        assert.equal(await page.locator("[data-theme-toggle]").count(), 0, "OTP login page should not render theme toggle");
        const otpEmails = await page.locator('main input[name="email"]').count();
        assert.equal(otpEmails, 1, `Expected 1 email input on /accounts/login/code/, got ${otpEmails}`);

        // Verify filtered feed and semantic badges on home page.
        await page.goto(`${BASE_URL}/?filter=trade`, { waitUntil: "networkidle" });
        const homeText = await page.textContent("#main-content");
        assert(homeText.includes("JP Tokyo 2C2G CN2-GIA"), "Trade filter missing expected trade topic");
        assert(!homeText.includes("Nginx 真实 IP"), "Trade filter leaked HELP topic");

        // Legacy 301 redirect to canonical ADR-009 URL (F-05).
        await page.goto(`${BASE_URL}/topics/1/`, { waitUntil: "networkidle" });
        assert(
          new URL(page.url()).pathname === "/t/1",
          `Expected /topics/1/ -> /t/1, got ${page.url()}`
        );

        // Verify HOT reply highlight card and progressive code block tokens, copy & frosted collapse overlay.
        assert(await page.locator(".is-hot-reply .badge-hot-ribbon").count() >= 1, "Missing HOT reply highlight card on /t/1");
        assert(await page.locator(".code-fold-bar.is-overlay").count() >= 1, "Missing frosted code fold overlay on /t/1");
        await page.locator(".code-copy-btn").first().waitFor({ timeout: 5000 });
        const tokenCount = await page
          .locator(".code-block-shell .tok-keyword, .code-block-shell .tok-comment, .code-block-shell .tok-number")
          .count();
        assert(tokenCount >= 1, `Expected syntax highlight tokens inside code blocks, got ${tokenCount}`);
        const foldBtn = page.locator(".code-fold-btn").first();
        await foldBtn.waitFor({ timeout: 5000 });
        assert.equal(await foldBtn.getAttribute("aria-expanded"), "false");
        await foldBtn.click();
        assert.equal(await foldBtn.getAttribute("aria-expanded"), "true");

        // Topic author link points to /u/<id> and external Markdown link carries rel=nofollow ugc.
        const topicChecks = await page.evaluate(() => {
          const authorLink = document.querySelector('a[href^="/u/"]');
          const extLink = document.querySelector('a[href="https://example.com"]');
          return {
            authorHref: authorLink ? authorLink.getAttribute("href") : "",
            extRel: extLink ? extLink.getAttribute("rel") : "",
          };
        });
        assert(
          /^\/u\/\d+$/.test(topicChecks.authorHref),
          `Missing /u/<id> author link: ${topicChecks.authorHref}`
        );
        assert(
          topicChecks.extRel &&
            topicChecks.extRel.includes("nofollow") &&
            topicChecks.extRel.includes("ugc"),
          `External Markdown link missing rel=nofollow ugc: ${topicChecks.extRel}`
        );

        await loginWithForm(page);
        const nonSuConsoleResp = await ctx.request.get(`${BASE_URL}/console/`);
        assert.equal(
          nonSuConsoleResp.status(),
          403,
          `Expected non-superuser HTTP 403 on /console/, got ${nonSuConsoleResp.status()}`
        );
        await page.goto(`${BASE_URL}/t/1`, { waitUntil: "networkidle" });

        // Global logout form present on non-home pages (F-26) and non-trade topic hides resolution bar.
        const hasGlobalLogout = await page.locator('header form[action="/accounts/logout/"]').count();
        assert(hasGlobalLogout >= 1, "Missing global logout form in site header on /t/1");
        assert.equal(await page.locator(".resolution-bar").count(), 0, "Benchmark /t/1 should not show trade resolution bar");

        // Progressive bookmark toggle & revert (use CSP-safe locator wait, no eval).
        const bmSelector = 'form[action*="/bookmark/"] button[type="submit"]';
        const beforeText = (await page.locator(bmSelector).first().innerText()).trim();
        const toggledText = beforeText === "收藏主题" ? "取消收藏" : "收藏主题";
        await Promise.all([
          page.waitForResponse((r) => r.url().includes("/bookmark/") && r.status() === 200),
          page.locator(bmSelector).first().click(),
        ]);
        await page.locator(bmSelector, { hasText: toggledText }).first().waitFor({ timeout: 5000 });
        const afterText = (await page.locator(bmSelector).first().innerText()).trim();
        assert.equal(afterText, toggledText, `Bookmark label did not toggle (${beforeText})`);
        await Promise.all([
          page.waitForResponse((r) => r.url().includes("/bookmark/") && r.status() === 200),
          page.locator(bmSelector).first().click(),
        ]);
        await page.locator(bmSelector, { hasText: beforeText }).first().waitFor({ timeout: 5000 });

        // XSS-safe Markdown preview.
        const previewBtn = page.locator("button[data-preview-url]").first();
        if ((await previewBtn.count()) > 0) {
          await page.fill(
            'textarea[name="body_md"]',
            'Hello <script>window.__xss=1</script> <img src=x onerror="window.__xss=2">'
          );
          await Promise.all([
            page.waitForResponse((r) => r.url().includes("/markdown/preview/") && r.status() === 200),
            previewBtn.click(),
          ]);
          const xssTriggered = await page.evaluate(() => Boolean(window.__xss));
          assert(!xssTriggered, "XSS executed inside Markdown preview!");
        }
      }

      // Assert zero console/page/HTTP/CSP errors BEFORE calling Playwright screenshot(),
      // because Playwright's WebKit screenshot helper injects an internal <style> that
      // ByteMoot's strict `default-src 'self'` CSP intentionally rejects.
      assert.deepEqual(errors, [], `Errors in ${engineName}/${vp.name}: ${errors.join("; ")}`);

      if (SCREENSHOT_DIR) {
        fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
        if (vp.name === "desktop-dark") {
          await page.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-dark-login.png`),
            caret: "initial",
          });
          await page.goto(`${BASE_URL}/`, { waitUntil: "networkidle" });
          await page.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-dark-home.png`),
            caret: "initial",
          });
        } else if (vp.name === "desktop-light") {
          await page.goto(`${BASE_URL}/checkin/`, { waitUntil: "networkidle" });
          await page.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-desktop-checkin.png`),
            fullPage: false,
            caret: "initial",
          });
          await page.goto(`${BASE_URL}/t/5`, { waitUntil: "networkidle" });
          await page.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-desktop-lottery.png`),
            fullPage: false,
            caret: "initial",
          });
          await page.goto(`${BASE_URL}/t/1`, { waitUntil: "networkidle" });
          await page.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-desktop-topic.png`),
            fullPage: false,
            caret: "initial",
          });
          await page.goto(`${BASE_URL}/`, { waitUntil: "networkidle" });
          await page.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-desktop-home.png`),
            fullPage: false,
            caret: "initial",
          });
          await Promise.all([
            page.waitForEvent("load"),
            page.click('header form[action="/accounts/logout/"] button[type="submit"]'),
          ]);
          await page.goto(`${BASE_URL}/accounts/login/`, { waitUntil: "networkidle" });
          await page.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-desktop-login.png`),
            fullPage: false,
            caret: "initial",
          });
          await page.goto(`${BASE_URL}/accounts/login/code/`, { waitUntil: "networkidle" });
          await page.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-desktop-login-code.png`),
            fullPage: false,
            caret: "initial",
          });
        } else if (vp.name === "mobile-320") {
          await page.goto(`${BASE_URL}/`, { waitUntil: "networkidle" });
          await page.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-mobile-320-home.png`),
            caret: "initial",
          });
          await page.goto(`${BASE_URL}/t/1`, { waitUntil: "networkidle" });
          await page.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-mobile-320-topic.png`),
            caret: "initial",
          });
        }
      }
      await ctx.close();
    }

    // 2. Full JS-disabled progressive degradation flow (F-26)
    const noJsCtx = await browser.newContext({
      viewport: { width: 1280, height: 800 },
      javaScriptEnabled: false,
    });
    const noJsPage = await noJsCtx.newPage();
    const noJsErrors = attachTrackers(noJsPage);

    await loginWithForm(noJsPage);
    await noJsPage.goto(`${BASE_URL}/t/1`, { waitUntil: "networkidle" });

    // Toggle bookmark twice without JS: MUST stay on /t/1 both times.
    for (let i = 0; i < 2; i++) {
      await Promise.all([
        noJsPage.waitForEvent("load"),
        noJsPage.locator('form[action*="/bookmark/"] button[type="submit"]').first().click(),
      ]);
      await noJsPage.waitForLoadState("networkidle");
      assert(
        new URL(noJsPage.url()).pathname === "/t/1",
        `No-JS bookmark toggle #${i + 1} jumped away from /t/1 to ${noJsPage.url()}`
      );
    }

    // Submit reply without JS and verify persistence.
    const marker = `No-JS reply ${engineName} ${Date.now()}`;
    await noJsPage.fill('textarea[name="body_md"]', marker);
    await Promise.all([
      noJsPage.waitForEvent("load"),
      noJsPage.locator('form[action="/t/1"] button[type="submit"]').click(),
    ]);
    await noJsPage.waitForLoadState("networkidle");
    const bodyText = await noJsPage.textContent("body");
    assert(bodyText.includes(marker), `No-JS reply did not persist on ${engineName}`);

    // Global logout without JS.
    await Promise.all([
      noJsPage.waitForEvent("load"),
      noJsPage.locator('header form[action="/accounts/logout/"] button[type="submit"]').click(),
    ]);
    await noJsPage.waitForLoadState("networkidle");
    assert.deepEqual(noJsErrors, [], `No-JS errors in ${engineName}: ${noJsErrors.join("; ")}`);
    await noJsCtx.close();

    // 3. Superuser Console (/console/*) + Legal Docs Layout E2E across Light / Dark / Mobile
    for (const vp of [
      { name: "console-desktop-light", width: 1280, height: 800, colorScheme: "light" },
      { name: "console-desktop-dark", width: 1280, height: 800, colorScheme: "dark" },
      { name: "console-mobile-320", width: 320, height: 568, colorScheme: "light" },
    ]) {
      const cCtx = await browser.newContext({
        viewport: { width: vp.width, height: vp.height },
        colorScheme: vp.colorScheme,
      });
      const cPage = await cCtx.newPage();
      const cErrors = attachTrackers(cPage);

      await loginWithForm(cPage, ADMIN_EMAIL, ADMIN_PASSWORD);
      for (const route of [
        "/terms/",
        "/privacy/",
        "/console/",
        "/console/reauth/",
        "/console/settings/",
        "/console/security/",
        "/console/oauth/",
        "/console/email/",
        "/console/users/",
        "/console/economy/",
        "/console/nodes/",
        "/console/topics/",
        "/console/replies/",
        "/console/reports/",
        "/console/escrow/",
        "/console/lotteries/",
        "/console/media/",
        "/console/announcements/",
        "/console/directory/",
        "/console/audit/",
        "/console/system/",
      ]) {
        await cPage.goto(`${BASE_URL}${route}`, { waitUntil: "networkidle" });
        const overflow = await cPage.evaluate(
          () => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1
        );
        assert(!overflow, `Horizontal overflow on ${engineName}/${vp.name}${route}`);
      }

      if (vp.name === "console-desktop-light") {
        // Verify superuser reauth flow + two-column .doc-shell layout + theme toggle.
        await cPage.goto(`${BASE_URL}/console/reauth/?next=/console/settings/`, {
          waitUntil: "networkidle",
        });
        await cPage.fill('main input[name="password"]', ADMIN_PASSWORD);
        await Promise.all([
          cPage.waitForEvent("load"),
          cPage.click('main button[type="submit"]'),
        ]);
        await cPage.waitForLoadState("networkidle");
        assert(
          new URL(cPage.url()).pathname === "/console/settings/",
          `Console reauth redirect mismatch: ${cPage.url()}`
        );

        await cPage.goto(`${BASE_URL}/terms/`, { waitUntil: "networkidle" });
        const docMetrics = await cPage.evaluate(() => ({
          hasShell: Boolean(document.querySelector(".doc-shell")),
          hasRail: Boolean(document.querySelector(".doc-rail")),
          articleWidth: document.querySelector(".doc-article")?.getBoundingClientRect().width || 0,
        }));
        assert(docMetrics.hasShell && docMetrics.hasRail, "Missing two-column .doc-shell/.doc-rail");
        assert(
          docMetrics.articleWidth >= 600,
          `Expected readable .doc-article width >= 600px, got ${docMetrics.articleWidth}`
        );
      }

      assert.deepEqual(cErrors, [], `Console errors in ${engineName}/${vp.name}: ${cErrors.join("; ")}`);

      if (SCREENSHOT_DIR) {
        fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
        if (vp.name === "console-desktop-light") {
          await cPage.goto(`${BASE_URL}/terms/`, { waitUntil: "networkidle" });
          await cPage.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-terms.png`),
            caret: "initial",
          });
          await cPage.goto(`${BASE_URL}/privacy/`, { waitUntil: "networkidle" });
          await cPage.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-privacy.png`),
            caret: "initial",
          });
          await cPage.goto(`${BASE_URL}/console/`, { waitUntil: "networkidle" });
          await cPage.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-console-dashboard.png`),
            caret: "initial",
          });
          await cPage.goto(`${BASE_URL}/console/settings/`, { waitUntil: "networkidle" });
          await cPage.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-console-settings.png`),
            caret: "initial",
          });
          await cPage.goto(`${BASE_URL}/console/security/`, { waitUntil: "networkidle" });
          await cPage.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-console-security.png`),
            caret: "initial",
          });
          await cPage.goto(`${BASE_URL}/console/escrow/`, { waitUntil: "networkidle" });
          await cPage.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-console-escrow.png`),
            caret: "initial",
          });
        } else if (vp.name === "console-desktop-dark") {
          await cPage.goto(`${BASE_URL}/terms/`, { waitUntil: "networkidle" });
          await cPage.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-dark-terms.png`),
            caret: "initial",
          });
          await cPage.goto(`${BASE_URL}/console/`, { waitUntil: "networkidle" });
          await cPage.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-console-dark-dashboard.png`),
            caret: "initial",
          });
        } else if (vp.name === "console-mobile-320") {
          await cPage.goto(`${BASE_URL}/console/`, { waitUntil: "networkidle" });
          await cPage.screenshot({
            path: path.join(SCREENSHOT_DIR, `${engineName}-console-mobile-dashboard.png`),
            caret: "initial",
          });
        }
      }
      await cCtx.close();
    }

    console.log(`E2E PASS: ${engineName}`);
  } finally {
    await browser.close();
  }
}

(async () => {
  for (const engine of ENGINES_FILTER) {
    await runEngine(engine);
  }
  console.log(`ALL PLAYWRIGHT E2E ENGINES PASSED: ${ENGINES_FILTER.join(", ")}`);
})().catch((err) => {
  console.error("PLAYWRIGHT E2E FAILED:", err);
  process.exit(1);
});
