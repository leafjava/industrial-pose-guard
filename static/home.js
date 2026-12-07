/* ==========================================================================
   Industrial Pose Guard — 首页（/）
   只做两件事：顶栏滚动阴影 + 「1号工位真实状态」状态条。
   状态条直接读 /safety/api/summary 与 /safety/api/speaker；接口不可用时
   退化成一行灰色说明，不阻塞页面。
   ========================================================================== */
(function () {
    "use strict";

    /* ------------------------------------------------------------ 顶栏 */
    function initTopbar() {
        var bar = document.querySelector(".topbar");
        if (!bar) return;

        var onScroll = function () {
            bar.classList.toggle("is-stuck", window.scrollY > 4);
        };
        onScroll();
        window.addEventListener("scroll", onScroll, { passive: true });
    }

    /* ---------------------------------------------------- 工位实时状态 */
    function setItem(el, value, tone) {
        if (!el) return;
        var text = el.querySelector("b");
        if (text) text.textContent = value;
        el.classList.remove("is-warn", "is-good", "is-muted");
        if (tone) el.classList.add(tone);
    }

    function speakerText(speaker) {
        if (!speaker) return { value: "—", tone: "is-muted" };
        if (speaker.enabled === false) return { value: "未启用", tone: "is-muted" };
        if (speaker.state === "error") return { value: "异常", tone: "is-warn" };
        if (speaker.state === "speaking") return { value: "正在播报", tone: "is-good" };
        if (speaker.state === "disabled") return { value: "未启用", tone: "is-muted" };
        return { value: "在线 · 待命", tone: "is-good" };
    }

    function initLiveStrip() {
        var root = document.getElementById("stationLive");
        if (!root) return;

        var pendingEl = document.getElementById("livePending");
        var speakerEl = document.getElementById("liveSpeaker");
        var totalEl = document.getElementById("liveTotal");
        var noteEl = document.getElementById("liveNote");
        var timer = 0;

        function markUnavailable() {
            root.dataset.state = "error";
            setItem(pendingEl, "—", "is-muted");
            setItem(speakerEl, "—", "is-muted");
            setItem(totalEl, "—", "is-muted");
            if (noteEl) noteEl.textContent = "未连接到监测服务，进监测页开启摄像头后这里会实时更新";
        }

        function render(summary, speaker) {
            root.dataset.state = "live";

            var pending = Number(summary.unacknowledged || 0);
            var total = Number(summary.total || 0);
            setItem(pendingEl, pending > 0 ? pending + " 条" : "0 条", pending > 0 ? "is-warn" : "is-good");
            setItem(totalEl, total > 0 ? total + " 条" : "0 条", total > 0 ? null : "is-muted");

            var sp = speakerText(speaker);
            setItem(speakerEl, sp.value, sp.tone);

            if (!noteEl) return;
            if (speaker && speaker.current_message) {
                noteEl.textContent = "正在播报：" + speaker.current_message;
            } else if (speaker && speaker.last_message) {
                noteEl.textContent = "最近一次播报：" + speaker.last_message;
            } else if (total === 0) {
                noteEl.textContent = "本班次还没有告警，工位状态正常";
            } else {
                noteEl.textContent = "已记录 " + total + " 条告警，待确认 " + pending + " 条";
            }
        }

        function load() {
            return Promise.all([
                fetch("/safety/api/summary", { headers: { Accept: "application/json" }, cache: "no-store" }),
                fetch("/safety/api/speaker", { headers: { Accept: "application/json" }, cache: "no-store" })
            ])
                .then(function (responses) {
                    if (!responses[0].ok || !responses[1].ok) throw new Error("bad status");
                    return Promise.all([responses[0].json(), responses[1].json()]);
                })
                .then(function (data) {
                    render(data[0] || {}, data[1] || {});
                })
                .catch(markUnavailable);
        }

        function schedule() {
            window.clearInterval(timer);
            timer = window.setInterval(function () {
                if (document.hidden) return;
                load();
            }, 15000);
        }

        load();
        schedule();
        document.addEventListener("visibilitychange", function () {
            if (!document.hidden) load();
        });
    }

    function boot() {
        initTopbar();
        initLiveStrip();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", boot);
    } else {
        boot();
    }
})();