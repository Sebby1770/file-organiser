/** Exercise the desktop, an entirely offline recipient, and a second desktop session.
 * Run at the repository root with Playwright installed. Only temporary test files are used. */
"use strict";
const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");
const python = process.env.PYTHON || "python";
const button = (page, name) => page.getByRole("button", { name, exact: true });
const shots = process.env.CAPTURE_EXCHANGE === "1";
async function capture(page, name) {
  if (shots)
    await page.screenshot({
      path: "output/playwright/" + name + ".png",
      fullPage: name !== "exchange-gallery",
    });
}

async function start(root, seed) {
  const child = spawn(
    python,
    [
      "-u",
      "-c",
      [
        "from file_organiser.projects import ProjectStore",
        "from file_organiser.app_server import serve_app",
        "from pathlib import Path",
        "import sys",
        "if sys.argv[2]=='seed':",
        "    store=ProjectStore()",
        "    store.scan(store.register(Path(sys.argv[1]))['id'])",
        "serve_app(port=0,open_browser=False)",
      ].join("\n"),
      path.join(root, "Source"),
      seed ? "seed" : "reopen",
    ],
    {
      env: { ...process.env, FILE_ORGANISER_DATA_DIR: path.join(root, "library") },
      stdio: ["ignore", "pipe", "inherit"],
    },
  );
  return new Promise((resolve, reject) => {
    let message = "";
    const timeout = setTimeout(() => {
      child.kill();
      reject(Error("Local app failed to start."));
    }, 20000);
    child.once("error", (err) => {
      clearTimeout(timeout);
      reject(err);
    });
    child.once("exit", () => {
      clearTimeout(timeout);
      reject(Error("Local app exited before it was ready."));
    });
    child.stdout.on("data", (chunk) => {
      message += chunk;
      const match = message.match(/http:\/\/127\.0\.0\.1:\d+(?=\s)/);
      if (!match) return;
      clearTimeout(timeout);
      resolve({
        url: match[0],
        async close() {
          if (child.exitCode === null && !child.signalCode) {
            const exit = once(child, "exit");
            child.kill();
            await exit;
          }
        },
      });
    });
  });
}

async function client(browser, folder, replyPath, errors) {
  const offline = await browser.newContext({ offline: true, viewport: { width: 1280, height: 960 } });
  const page = await offline.newPage();
  page.on("pageerror", (err) => errors.push(err.message));
  page.on("request", (r) => {
    if (!/^(file|blob|data):/.test(r.url())) errors.push("External request " + r.url());
  });
  page.setDefaultTimeout(12000);
  await page.goto(pathToFileURL(path.join(folder, "Start here.html")).href);
  await page.locator("#folder").setInputFiles(path.join(folder, "Files"));
  await page.getByText("All files matched", { exact: true }).waitFor();
  await button(page, "Preview icon.jpg").click();
  await page.locator("dialog img").evaluate((image) => image.decode());
  const dialog = page.getByRole("dialog");
  await button(dialog, "Approve").click();
  await page.keyboard.press("ArrowRight");
  await dialog.getByRole("heading", { name: "og.png" }).waitFor();
  await page.locator("dialog img").evaluate((image) => image.decode());
  await button(dialog, "Request changes").click();
  await dialog.getByRole("textbox").fill("Please use the wider crop for the newsletter.");
  await capture(page, "exchange-gallery");
  await button(dialog, "Close").click();
  await button(page.getByRole("article", { name: "Credits.txt" }), "Approve").click();
  await page.getByLabel("Your name").fill("Morgan · Editorial");
  await page
    .getByLabel("Overall note")
    .fill("The credits and icon look good. Please send just the updated artwork.");
  await page.setViewportSize({ width: 390, height: 844 });
  assert(await page.locator("body").evaluate((el) => el.scrollWidth <= window.innerWidth));
  await page.setViewportSize({ width: 1280, height: 960 });
  const download = page.waitForEvent("download");
  await button(page, "Download review").click();
  await (await download).saveAs(replyPath);
  const raw = fs.readFileSync(replyPath, "utf8"),
    feedback = JSON.parse(raw);
  assert.equal(feedback.checked, true);
  assert(!/og\.png|icon\.jpg|Credits\.txt|Invoice\.pdf/.test(raw));
  assert.equal(feedback.items.filter((i) => i.decision === "changes").length, 1);
  assert.equal(feedback.items.length, 3);
  await capture(page, "exchange-receipt");
  await offline.close();
}

async function exchange() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "organiser-exchange-"));
  let app, browser;
  try {
    const source = path.join(root, "Source"),
      out = path.join(root, "Deliveries"),
      reply = path.join(root, "reply.json");
    fs.mkdirSync(source);
    fs.mkdirSync(out);
    for (const file of ["icon.jpg", "og.png"])
      fs.copyFileSync(path.join("docs", file), path.join(source, file));
    fs.writeFileSync(path.join(source, "Invoice.pdf"), "Private");
    fs.writeFileSync(path.join(source, "Credits.txt"), "Sample project");
    app = await start(root, true);
    browser = await chromium.launch(
      process.env.CHROME_CHANNEL ? { channel: process.env.CHROME_CHANNEL } : {},
    );
    const page = await browser.newPage({ viewport: { width: 1320, height: 1020 } });
    page.setDefaultTimeout(15000);
    const errors = [];
    page.on("pageerror", (err) => errors.push(err.message));
    await page.goto(app.url);
    await button(page, "Handoffs").click();
    await button(page, "Select matches").click();
    await button(page, "Selected (3)").waitFor();
    assert(!(await page.getByRole("checkbox", { name: /Invoice/ }).isChecked()));
    await page.getByLabel("Package title").fill("Autumn campaign · First cut");
    await page.getByLabel("From (optional)").fill("Coastline Studio");
    await page.getByLabel("Save under an existing folder").fill(out);
    await page.locator("#ho-layout").selectOption("flat");
    await button(page, "Prepare for review →").click();
    await button(page, "Create package").click();
    await button(page, "Copy and verify").click();
    await button(page, "Create verified ZIP").click();
    await button(page, "Create and check ZIP").click();
    await page.getByText(/ZIP created and verified/).waitFor();
    const file = fs.readdirSync(out).find((p) => p.endsWith(".zip"));
    assert(file);
    const checksum = await page.locator("#ho-detail .ho-fields > code").textContent();
    await button(page, "Verify a package").click();
    await page.locator("#ho-path").fill(path.join(out, file));
    await page.locator("#ho-checksum").fill(checksum);
    await button(page, "Verify files").click();
    await page.getByText("ZIP verified", { exact: true }).waitFor();
    // Read only known members from our newly generated ZIP into fresh paths.
    const received = path.join(root, "Received");
    execFileSync(python, [
      "-c",
      [
        "from pathlib import Path",
        "from zipfile import ZipFile",
        "import sys",
        "source,received=map(Path,sys.argv[1:])",
        "(received/'Files').mkdir(parents=True)",
        "with ZipFile(source) as z:",
        "    for name in ['Start here.html','Delivery.json','Files/Credits.txt','Files/icon.jpg','Files/og.png']:",
        "        (received/name).write_bytes(z.read(source.stem+'/'+name))",
      ].join("\n"),
      path.join(out, file),
      received,
    ]);
    await client(browser, received, reply, errors);
    await button(page, "Feedback").click();
    await page.locator("#ho-upload").setInputFiles(reply);
    await button(page, "Save review").click();
    await button(page, "Prepare requested changes").waitFor();
    await app.close();
    app = await start(root, false);
    await page.goto(app.url);
    await button(page, "Handoffs").click();
    await button(page, "Feedback").click();
    await page.getByRole("button", { name: /Morgan · Editorial/ }).click();
    await page.getByText("Please use the wider crop for the newsletter.").waitFor();
    await capture(page, "exchange-inbox");
    await button(page, "Prepare requested changes").click();
    await button(page, "Use current files").click();
    await button(page, "Selected (1)").waitFor();
    assert(await page.getByRole("checkbox", { name: /og\.png/ }).isChecked());
    assert.equal(await page.getByRole("checkbox").count(), 1);
    assert.deepEqual(errors, []);
    console.log(
      "Passed ZIP export and verification, offline media review, saved reply, restart and one-file revision.",
    );
  } finally {
    if (browser) await browser.close();
    if (app) await app.close();
    fs.rmSync(root, { recursive: true, force: true });
  }
}
exchange().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
