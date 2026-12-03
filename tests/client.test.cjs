const test = require("node:test");
const assert = require("node:assert/strict");
const {configure} = require("../kuma-client.cjs");

function kuma() {
    const lists = {channels: [], monitors: {}};
    const state = {fresh: true, settings: {serverTimezone: "UTC"}, tests: 0};
    const socket = {
        timeout() { return this; },
        async emitWithAck(event, ...args) {
            switch (event) {
                case "needSetup": return state.fresh;
                case "setup": state.fresh = false; break;
                case "login": break;
                case "getSettings": return {ok: true, data: {...state.settings}};
                case "setSettings": state.settings = args[0]; break;
                case "testNotification": state.tests++; return {ok: !state.smtpBroken};
                case "addNotification": {
                    const [p, id] = args;
                    const assigned = id ?? (lists.channels.length + 1);
                    lists.channels = lists.channels.filter(c => c.id !== assigned);
                    lists.channels.push({id: assigned, name: p.name, isDefault: p.isDefault, config: JSON.stringify(p)});
                    return {ok: true, id: assigned};
                }
                case "getMonitorList": break;
                case "add": {
                    const id = Object.keys(lists.monitors).length + 1;
                    lists.monitors[id] = args[0];
                    return {ok: true, monitorID: id};
                }
                case "getMonitor": return {ok: true, monitor: lists.monitors[args[0]]};
                default: throw Error(event);
            }
            return {ok: true};
        }
    };
    return {run: input => configure(socket, input, lists), state, lists};
}
const smtp = {name: "Operations", smtpHost: "smtp.example.org", isDefault: true, test: true};
const monitor = {name: "API", url: "https://api.example.org/health", checkDomain: true};

test("fresh install, retry, second channel and matching URL", async () => {
    const {run, state, lists} = kuma();
    await run({install:true, smtp, monitor});
    await run({install:true, smtp, monitor});
    await run({smtp:{...smtp, name:"On-call", test:false}});
    assert.equal(state.fresh, false);
    assert.deepEqual(state.settings.tlsExpiryNotifyDays, [7,14,30]);
    assert.equal(state.settings.serverTimezone, "UTC");
    assert.equal(lists.channels.length, 2);
    assert.deepEqual(Object.keys(lists.monitors), ["1"]);
    assert.deepEqual(lists.monitors[1].notificationIDList, {"1":true});
    assert.equal(lists.monitors[1].expiryNotification,true);
    assert.equal(state.tests, 2);
});
test("failed SMTP test and colliding names preserve existing channels", async () => {
    const {run, state, lists} = kuma();
    await run({install:true, smtp});
    await assert.rejects(run({smtp:{...smtp, smtpHost:"other.example.org"}}), /already has this name/);
    state.smtpBroken = true;
    await assert.rejects(run({smtp:{...smtp, name:"New"}}), /test failed/);
    assert.equal(lists.channels.length, 1);
    assert.equal(lists.channels[0].name, "Operations");
});
test("configure mode never creates an administrator", async () => {
    const {run, state} = kuma();
    await assert.rejects(run({install:false}), /No administrator/);
    assert.equal(state.fresh, true);
});
