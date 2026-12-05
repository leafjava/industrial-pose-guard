/* ==========================================================================
   事件中心 — 拉取、筛选、展开、确认
   ========================================================================== */
(function () {
    "use strict";

    var $ = function (id) { return document.getElementById(id); };

    var tbody = $("eventsBody");
    var emptyState = $("eventsEmpty");
    var totalCount = $("totalCount");
    var openCount = $("openCount");
    var topRisk = $("topRisk");
    var topRiskNote = $("topRiskNote");
    var filterButtons = Array.prototype.slice.call(document.querySelectorAll("#filterSeg button"));
    var stationLabel = $("eventsStation");

    var events = [];
    var filter = "all";
    var openRows = {};

    var SEV_ICON = {
        critical: '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><path d="M8.2 2.6h7.6L21.4 8.2v7.6L15.8 21.4H8.2L2.6 15.8V8.2z"/><path d="M12 6.5h1.4v7H12zM12 15.2h1.4v1.6H12z" fill="#fff"/></svg>',
        high: '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2.6 22 20.6H2z"/><path d="M11.2 8.6h1.6v6h-1.6zM11.2 16h1.6v1.6h-1.6z" fill="#fff"/></svg>',
        medium: '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="12" r="10"/><path d="M11.2 6.6h1.6v7h-1.6zM11.2 15.4h1.6v1.6h-1.6z" fill="#fff"/></svg>',
        low: '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="12" r="5"/></svg>'
    };

    var VOICE_ON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9.5h3.2L12 5.4v13.2L7.2 14.5H4z"/><path d="m16 9.5 2.4 2.4 4-4.6"/></svg>';
    var VOICE_OFF = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9.5h3.2L12 5.4v13.2L7.2 14.5H4z"/><path d="m16 9.5 5 5M21 9.5l-5 5"/></svg>';

    function esc(value) {
        return String(value == null ? "" : value)
            .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    }

    function severityLabel(severity) {
        if (severity === "critical") return "严重";
        if (severity === "high") return "高";
        if (severity === "medium") return "中";
        return "低";
    }

    function severityKey(severity) {
        return severity === "critical" ? "critical" : "high";
    }

    function timeOf(iso) {
        var date = new Date(iso);
        if (isNaN(date.getTime())) return "—";
        var today = new Date();
        var sameDay = date.getFullYear() === today.getFullYear()
            && date.getMonth() === today.getMonth()
            && date.getDate() === today.getDate();
        if (sameDay) {
            return date.toLocaleTimeString("zh-CN", { hour12: false });
        }
        var pad = function (value) { return String(value).padStart(2, "0"); };
        return pad(date.getMonth() + 1) + "-" + pad(date.getDate()) + " "
            + date.toLocaleTimeString("zh-CN", { hour12: false });
    }

    function toast(message, isError) {
        var node = document.createElement("div");
        node.className = "toast" + (isError ? " is-error" : "");
        node.textContent = message;
        document.body.appendChild(node);
        setTimeout(function () { node.remove(); }, 2600);
    }

    function snapshotUrl(path) {
        if (!path) return "";
        var parts = String(path).split(/[\\/]/);
        return "/safety/snapshots/" + encodeURIComponent(parts[parts.length - 1]);
    }

    function factLabel(key) {
        var labels = {
            torso_angle: "躯干倾角",
            threshold: "阈值",
            angle_threshold: "角度阈值",
            ratio_threshold: "比例阈值",
            bbox_aspect_ratio: "宽高比",
            active_duration: "持续",
            absent_seconds: "离开时长",
            entered_keypoints: "进入的关键点",
            part: "部位",
            outside_wrists: "离开的手",
            hands_in_zone: "在操作位的手",
            left_wrist_travel_ratio: "左手位移",
            right_wrist_travel_ratio: "右手位移",
            window_seconds: "观察窗口",
            head_drop_ratio: "头部高度",
            offset_ratio: "头部偏移",
            distance_px: "距离",
            threshold_px: "阈值距离",
            difference_px: "高度差",
            raised: "抬起",
            helmet_confidence: "安全帽置信度",
            head_confidence: "头部置信度",
            method: "判定方式"
        };
        return labels[key] || key;
    }

    function renderStats() {
        var total = events.length;
        var pending = events.filter(function (event) { return !event.acknowledged; }).length;
        totalCount.textContent = String(total);
        totalCount.classList.toggle("is-zero", total === 0);
        openCount.textContent = String(pending);
        openCount.classList.toggle("is-zero", pending === 0);

        var counts = {};
        events.forEach(function (event) {
            counts[event.rule_name] = (counts[event.rule_name] || 0) + 1;
        });
        var best = null;
        Object.keys(counts).forEach(function (name) {
            if (!best || counts[name] > counts[best]) best = name;
        });
        if (best) {
            topRisk.textContent = best;
            topRiskNote.textContent = "出现 " + counts[best] + " 次";
        } else {
            topRisk.textContent = "—";
            topRiskNote.textContent = "暂无风险记录";
        }
    }

    function render() {
        renderStats();
        var visible = events.filter(function (event) {
            if (filter === "open") return !event.acknowledged;
            if (filter === "acked") return !!event.acknowledged;
            return true;
        });

        if (!visible.length) {
            tbody.innerHTML = "";
            emptyState.hidden = false;
            return;
        }
        emptyState.hidden = true;
        tbody.innerHTML = visible.map(function (event) {
            var severity = severityKey(event.severity);
            var acked = !!event.acknowledged;
            var spoken = !!event.voice_spoken_at;
            var open = !!openRows[event.id];
            var detail = open ? detailRow(event) : "";
            return '<tr class="event-row' + (acked ? " is-acked" : "") + (open ? " is-open" : "") +
                '" data-id="' + esc(event.id) + '" tabindex="0">' +
                '<td class="cell-time">' + esc(timeOf(event.created_at)) + "</td>" +
                '<td><span class="sev-badge" data-severity="' + severity + '">' +
                (SEV_ICON[severity] || "") + severityLabel(event.severity) + "</span></td>" +
                '<td class="cell-risk">' + esc(event.rule_name) + "</td>" +
                '<td class="cell-station">' + esc(event.station) + "</td>" +
                '<td class="cell-message" title="' + esc(event.message) + '">' + esc(event.message) + "</td>" +
                '<td><span class="voice-tag' + (spoken ? " is-spoken" : "") + '">' +
                (spoken ? VOICE_ON : VOICE_OFF) + (spoken ? "已播报" : "未播报") + "</span></td>" +
                '<td><span class="state-chip' + (acked ? " is-acked" : "") + '">' +
                (acked ? "已确认" : "待确认") + "</span></td>" +
                '<td class="cell-action">' +
                (acked ? "—" : '<button class="btn btn-sm btn-secondary ack-btn" data-id="' + esc(event.id) +
                    '" type="button">确认</button>') +
                "</td></tr>" + detail;
        }).join("");
    }

    function detailRow(event) {
        var details = event.details || {};
        var facts = Object.keys(details).filter(function (key) {
            return key !== "active_duration" && key !== "method";
        }).slice(0, 6).map(function (key) {
            var value = details[key];
            if (Array.isArray(value)) value = value.join("、");
            return "<span>" + esc(factLabel(key)) + " <b>" + esc(value) + "</b></span>";
        }).join("");

        var shot = event.snapshot_path
            ? '<img class="snap-thumb" src="' + esc(snapshotUrl(event.snapshot_path)) +
              '" alt="告警截图" loading="lazy">'
            : '<div class="snap-empty">无截图</div>';

        var spoken = event.voice_spoken_at
            ? "喇叭已于 " + timeOf(event.voice_spoken_at) + " 播报"
            : "这条告警没有通过喇叭播报";

        return '<tr class="event-detail-row"><td colspan="8"><div class="detail-grid">' + shot +
            '<div class="detail-body">' +
            '<div class="detail-title">' + esc(event.rule_name) + " · " + esc(event.station) + "</div>" +
            '<div class="detail-facts"><span>判定依据</span>' + facts +
            "<span>持续 <b>" + esc(details.active_duration != null ? details.active_duration + " 秒" : "—") +
            "</b></span><span>人员 <b>#" + esc(event.track_id) + "</b></span></div>" +
            '<div class="detail-facts"><span>' + esc(spoken) + "</span></div>" +
            '<details class="disclosure"><summary>技术细节</summary><pre>' +
            esc(JSON.stringify(details, null, 2)) + "</pre></details>" +
            "</div></div></td></tr>";
    }

    async function acknowledge(eventId, button) {
        button.disabled = true;
        try {
            var response = await fetch("/safety/api/events/" + encodeURIComponent(eventId) + "/acknowledge", {
                method: "POST"
            });
            if (!response.ok) throw new Error("确认失败");
            events.forEach(function (event) {
                if (event.id === eventId) event.acknowledged = true;
            });
            render();
            toast("已确认这条告警");
        } catch (err) {
            button.disabled = false;
            toast("确认失败，请重试", true);
        }
    }

    async function load() {
        try {
            var response = await fetch("/safety/api/events?limit=300");
            var data = await response.json();
            if (!Array.isArray(data)) return;
            events = data;
            render();
        } catch (err) {
            toast("事件列表加载失败", true);
        }
    }

    function setUp() {
        filterButtons.forEach(function (button) {
            button.addEventListener("click", function () {
                filter = button.dataset.filter;
                filterButtons.forEach(function (item) {
                    item.classList.toggle("is-on", item === button);
                    item.setAttribute("aria-pressed", String(item === button));
                });
                render();
            });
        });

        tbody.addEventListener("click", function (event) {
            var ack = event.target.closest(".ack-btn");
            if (ack) {
                event.stopPropagation();
                acknowledge(ack.dataset.id, ack);
                return;
            }
            var row = event.target.closest("tr.event-row");
            if (!row) return;
            toggleRow(row.dataset.id);
        });

        tbody.addEventListener("keydown", function (event) {
            if (event.key !== "Enter" && event.key !== " ") return;
            var row = event.target.closest("tr.event-row");
            if (!row) return;
            event.preventDefault();
            toggleRow(row.dataset.id);
        });

        load();
        setInterval(load, 8000);
    }

    function toggleRow(id) {
        if (openRows[id]) {
            delete openRows[id];
        } else {
            openRows[id] = true;
        }
        render();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", setUp);
    } else {
        setUp();
    }
})();
