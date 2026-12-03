// Runs inside the official Kuma v2 image using its bundled socket.io-client.
// Only the program text is passed on the command line. Input arrives on stdin.
const fs = require("node:fs");

const subject = "[Uptime Alert] {{ status }} - {{ name }}";
const body = "UPTIME MONITORING ALERT\n\nService: {{ name }}\nStatus: {{ status }}\n" +
    "Target: {{ hostnameOrURL }}\n\n{{ msg }}\n\nDOWN: Investigate the service.\n" +
    "UP: Service has recovered.\nExpiry: Renew before expiration.";

async function configure(socket, input, lists) {
    async function call(event, ...args) {
        const reply = await socket.timeout(90000).emitWithAck(event, ...args);
        if (event === "needSetup" && typeof reply === "boolean") return reply;
        if (reply?.ok) return reply;
        if (event === "login") throw Error(reply?.tokenRequired ? "A current 2FA code is required." : "Kuma rejected the admin login.");
        if (event === "setup") throw Error("Administrator setup failed. Check password strength and rerun option 1.");
        if (event === "testNotification") throw Error("SMTP test failed. Check host, TLS, credentials and recipients. The channel was not saved.");
        throw Error("Kuma could not complete " + event + ". Inspect its container logs.");
    }
    const fresh = await call("needSetup");
    if (input.action === "probe") {
        console.log(fresh ? "fresh" : "ready");
        return;
    }
    if (fresh) {
        if (!input.install) throw Error("No administrator exists. Run option 1.");
        await call("setup", input.username, input.password);
        console.log("Created the Kuma administrator.");
    }
    await call("login", {username: input.username, password: input.password, token: input.token, remember: false});
    if (input.install) {
        const {data} = await call("getSettings");
        if (data.disableAuth) throw Error("Enable authentication in Kuma before publishing the administrator dashboard.");
        const days = [7, 14, 30];
        const keys = ["tlsExpiryNotifyDays", "domainExpiryNotifyDays"];
        if (keys.some(k => JSON.stringify(data[k]) !== JSON.stringify(days))) {
            for (const k of keys) data[k] = days;
            await call("setSettings", data, null);
            const {data: saved} = await call("getSettings");
            if (keys.some(k => JSON.stringify(saved[k]) !== JSON.stringify(days))) throw Error("Kuma did not save the expiry thresholds.");
        }
    } else if (input.publishing && (await call("getSettings")).data.disableAuth) {
        throw Error("Enable authentication in Kuma before publishing the administrator dashboard.");
    }

    if (!Array.isArray(lists.channels)) throw Error("Kuma did not send its notification list.");
    if (input.smtp) {
        const {replace, test, ...fields} = input.smtp;
        const profile = {...fields, type: "smtp", smtpIgnoreTLSError: false, smtpIgnoreSTARTTLS: false,
            htmlBody: false, customSubject: subject, customBody: body};
        const matches = lists.channels.filter(c => c.name === profile.name);
        if (matches.length > 1) throw Error("Multiple notifications have this name. Choose a unique name.");
        const existing = matches[0];
        const config = existing && (typeof existing.config === "string" ? JSON.parse(existing.config) : existing.config);
        if (existing && config?.type !== "smtp") throw Error("Another notification type already uses this name.");
        const differs = existing && Object.keys(profile).some(k => k !== "applyExisting" && config[k] !== profile[k]);
        if (differs && !replace) throw Error("An SMTP channel already has this name with different settings. Choose a new name or opt in to updating it.");
        const newConfig = {...config, ...profile};
        if (test) {
            await call("testNotification", newConfig);
            console.log("SMTP server accepted the test. Check the recipient inboxes for delivery.");
        }
        if (!existing || differs || profile.applyExisting) {
            const saved = await call("addNotification", newConfig, existing?.id ?? null);
            if (!lists.channels.some(c => String(c.id) === String(saved.id))) throw Error("Kuma did not confirm the saved channel.");
        }
        console.log("SMTP channel configured: " + profile.name);
    }
    if (input.monitor) {
        await call("getMonitorList");
        if (!lists.monitors || typeof lists.monitors !== "object") throw Error("Kuma did not send its monitor list.");
        const wanted = new URL(input.monitor.url).href;
        const exists = Object.values(lists.monitors).some(m => {
            if (m.type !== "http") return false;
            try { return new URL(m.url).href === wanted; } catch { return false; }
        });
        if (exists) {
            console.log("An HTTP monitor already checks this URL. Its settings were preserved.");
        } else {
            const notificationIDList = {};
            for (const c of lists.channels) if (c.isDefault) notificationIDList[c.id] = true;
            const result = await call("add", {name: input.monitor.name, url: wanted, type: "http", method: "GET", parent: null,
                interval: 60, retryInterval: 60, maxretries: 2, timeout: 30, maxredirects: 10,
                accepted_statuscodes: ["200-299"], ignoreTls: false, active: true,
                expiryNotification: wanted.startsWith("https:"), domainExpiryNotification: input.monitor.checkDomain,
                notificationIDList, conditions: []});
            const confirmed = await call("getMonitor", result.monitorID);
            if (new URL(confirmed.monitor.url).href !== wanted) throw Error("Kuma did not confirm the new monitor URL.");
            console.log("Created HTTP monitor #" + result.monitorID + ". The first heartbeat will appear on the dashboard.");
        }
    }
}

async function main() {
    const {io} = require("socket.io-client");
    const input = JSON.parse(fs.readFileSync(0, "utf8"));
    const socket = io("http://127.0.0.1:3001", {autoConnect: false, reconnection: false, timeout: 8000});
    const lists = {};
    socket.on("notificationList", data => { lists.channels = data; });
    socket.on("monitorList", data => { lists.monitors = data; });
    try {
        await new Promise((resolve, reject) => {
            socket.once("connect", resolve);
            socket.once("connect_error", () => reject(Error("Cannot connect to the Kuma application.")));
            socket.connect();
        });
        await configure(socket, input, lists);
    } finally {
        socket.close();
    }
}
if (typeof module !== "undefined" && module.parent) module.exports = {configure};
else main().catch(err => { console.error(err.message); process.exitCode = 1; });
