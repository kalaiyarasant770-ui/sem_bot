
// index.js

// ✅ Get vertical_id from login session (not dropdown)
let SELECTED_VERTICAL_ID = null;

document.addEventListener("DOMContentLoaded", () => {
  if (localStorage.getItem("loggedIn") !== "true") {
    window.location.href = "login.html";
    return;
  }

  // ✅ Load vertical_id from login session
  SELECTED_VERTICAL_ID = parseInt(localStorage.getItem("vertical_id"));
  const verticalName = localStorage.getItem("vertical_name");
  const username = localStorage.getItem("username");

  if (!SELECTED_VERTICAL_ID) {
    alert("Session expired. Please login again.");
    window.location.href = "login.html";
    return;
  }

  console.log(`✅ Session loaded: ${verticalName} (ID: ${SELECTED_VERTICAL_ID})`);
  
  // ✅ Display logged-in vertical name (optional)
  const verticalDisplay = document.getElementById("vertical-display");
  if (verticalDisplay) {
    verticalDisplay.textContent = `${verticalName}`;
  }

  const btn = document.getElementById("chatbot-btn");
  const container = document.getElementById("chatbot-container");
  const messagesDiv = document.getElementById("chatbot-messages");
  const input = document.getElementById("messageInput");
  const sendBtn = document.getElementById("send-btn");
  const uploadStatus = document.getElementById("uploadStatus");
  const fileInput = document.getElementById("fileInput");
  const sessionInfo = document.getElementById("sessionInfo");
  const clearChatBtn = document.getElementById("clear-chat-btn");
  const logoutBtn = document.getElementById("logout-btn");
  const closeBtn = document.getElementById("chatbot-close");

  let isProcessing = false;
  let sessionId = localStorage.getItem("chatbot_session_id");
  let messageCount = 0;

  function initSession() {
    if (!sessionId) {
      sessionId = null;
      sessionInfo.innerHTML = '<i class="fa-solid fa-comment"></i> New conversation';
    } else {
      sessionInfo.innerHTML = `<i class="fa-solid fa-comments"></i> Session active (${messageCount} messages)`;
    }
  }

  function updateSessionInfo() {
    if (sessionId) {
      sessionInfo.innerHTML = `<i class="fa-solid fa-comments"></i> Session active (${messageCount} messages)`;
    }
  }

  if (clearChatBtn) {
    clearChatBtn.addEventListener("click", async () => {
      if (!sessionId) {
        messagesDiv.innerHTML = '';
        messageCount = 0;
        return;
      }

      try {
        const res = await fetch(`${ACTIVE_CONFIG.BASE_URL}/chat/clear`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session_id: sessionId }),
        });

        if (res.ok) {
          messagesDiv.innerHTML = '';
          sessionId = null;
          messageCount = 0;
          localStorage.removeItem("chatbot_session_id");
          sessionInfo.innerHTML = '<i class="fa-solid fa-comment"></i> New conversation';
        }
      } catch (err) {
        console.error("Failed to clear:", err);
      }
    });
  }

  if (btn && container) {
    btn.addEventListener("click", () => {
      container.style.display = "flex";
      btn.style.display = "none";
      input.focus();
      initSession();
    });
  }

  if (closeBtn && btn && container) {
    closeBtn.addEventListener("click", () => {
      container.style.display = "none";
      btn.style.display = "flex";
    });
  }

  function fmtTime() {
    return new Date().toLocaleTimeString("en-US", {
      hour: "numeric",
      minute: "2-digit",
    });
  }

  function copyToClipboard(text, icon) {
    const tempDiv = document.createElement('div');
    tempDiv.innerHTML = text;
    const plainText = tempDiv.textContent || tempDiv.innerText || text;
    
    navigator.clipboard.writeText(plainText).then(() => {
      icon.classList.remove("fa-copy");
      icon.classList.add("fa-check");
      
      setTimeout(() => {
        icon.classList.remove("fa-check");
        icon.classList.add("fa-copy");
      }, 1000);
    }).catch(err => {
      console.error("Failed to copy:", err);
      alert("Copy failed!");
    });
  }


function formatMetricsResponse(content) {
  let formatted = content
    .replace(/\[METRICS_START\]/g, '')
    .replace(/\[METRICS_END\]/g, '')
    .trim();

  const lines = formatted.split('\n');
  let html = '';

  function safeParseDate(dateStr) {
    if (!dateStr || dateStr === 'N/A') return 'N/A';
    
    if (/^\d{2}-[A-Za-z]{3}-\d{4}\s+\d{2}:\d{2}$/.test(dateStr.trim())) {
      return dateStr.trim();
    }
    
    let cleaned = dateStr.trim();
    cleaned = cleaned.replace(/\.\d+/, '');
    cleaned = cleaned.replace(/[+-]\d{2}:\d{2}$/, '').replace(/Z$/, '');

    let d;
    if (cleaned.includes('T')) {
      d = new Date(cleaned);
    } else if (cleaned.includes(' ')) {
      d = new Date(cleaned.replace(' ', 'T'));
    } else {
      d = new Date(cleaned);
    }

    if (isNaN(d.getTime())) return dateStr;

    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 
                    'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    
    const day = String(d.getDate()).padStart(2, '0');
    const month = months[d.getMonth()];
    const year = d.getFullYear();
    const hours = String(d.getHours()).padStart(2, '0');
    const minutes = String(d.getMinutes()).padStart(2, '0');
    
    return `${day}-${month}-${year} ${hours}:${minutes}`;
  }

  for (let line of lines) {
    line = line.trim();
    if (!line) continue;

    if (line.endsWith('Performance:')) {
      html += `<div class="metric-title">${line}</div>`;
      continue;
    }

    if (line.startsWith('Start Time:') || line.startsWith('End Time:')) {
      const [label, value] = line.split(/:\s*/, 2);
      const display = safeParseDate(value.trim());
      html += `<div class="metric-line time-info">
                 <span class="metric-label">${label}:</span>
                 <span class="metric-value">${display}</span>
               </div>`;
      continue;
    }

    if (line.startsWith('Note:')) {
      // ✅ FIX: Extract everything after "Note: " without splitting on internal colons
      const noteContent = line.substring(5).trim(); // Remove "Note:" prefix
      html += `<div class="metric-line-note-line" style="margin-top: 12px; padding-top: 8px; border-top: 1px solid rgba(255,255,255,0.1);">
                 <span class="metric-label">Note:</span>
                 <span class="metric-value" style="opacity: 0.9;">${noteContent}</span>
               </div>`;
      continue;
    }

    if (line.includes(':')) {
      const colonIdx = line.indexOf(':');
      const label = line.substring(0, colonIdx).trim();
      const value = line.substring(colonIdx + 1).trim();
      html += `<div class="metric-line">
                 <span class="metric-label">${label}:</span>
                 <span class="metric-value">${value}</span>
               </div>`;
      continue;
    }

    html += `<div>${line}</div>`;
  }

  return html;
}

  function formatAdvisoryResponse(content) {
    let formatted = content.replace(/\[ADVISORY_START\]/g, '').replace(/\[ADVISORY_END\]/g, '').trim();
    const lines = formatted.split('\n').filter(l => l.trim());
    
    let html = '<ol>';
    for (let line of lines) {
      line = line.trim();
      line = line.replace(/^\d+\.\s*/, '');
      if (line) {
        html += `<li>${line}</li>`;
      }
    }
    html += '</ol>';
    
    return html;
  }

  /**
   * Format response time - FIX for NaN issue
   * Only show if response_time is a valid number
   */
  function formatResponseTime(seconds) {
    // ✅ FIX: Check if seconds is a valid number
    if (seconds === undefined || seconds === null || isNaN(seconds)) {
      return null; // Return null to indicate no response time
    }
    
    // ✅ Show milliseconds for very fast responses (< 1 second)
    if (seconds < 1) {
      const ms = Math.round(seconds * 1000);
      return `${ms}ms`;
    }
    
    if (seconds < 60) {
      return `${seconds.toFixed(2)}s`;
    }

    const mins = Math.floor(seconds / 60);
    const secs = (seconds % 60).toFixed(0);

    return `${mins}m ${secs}s`;
  }


  function addMessage(content, isUser = false, metadata = {}) {
    
    const row = document.createElement("div");
    row.className = `msg-row ${isUser ? "user" : "bot"}`;

    const bubble = document.createElement("div");
    bubble.className = `message ${isUser ? "user" : "bot"}`;
    
    if (!isUser) {
      if (content.includes('[METRICS_START]')) {
        bubble.classList.add('metrics-response');
        bubble.innerHTML = formatMetricsResponse(content);
      }
      else if (content.includes('[ADVISORY_START]')) {
        bubble.classList.add('advisory-response');
        bubble.innerHTML = formatAdvisoryResponse(content);
      }
      else {
        bubble.innerHTML = content.replace(/\n/g, '<br>');
      }
    } else {
      bubble.textContent = content;
    }

    const time = document.createElement("div");
    time.className = "msg-time";
    time.textContent = fmtTime();

    const copyIcon = document.createElement("i");
    copyIcon.className = "fa-solid fa-copy copy-btn";
    copyIcon.title = "Copy message";
    copyIcon.onclick = () => copyToClipboard(bubble.innerHTML, copyIcon);
    
    // ✅ FIX: Only show response time if it's a valid value
    const meta = document.createElement("div");
    const formattedTime = formatResponseTime(metadata.response_time);
    if (formattedTime) {
      meta.innerHTML = `<span>⚡ ${formattedTime}</span>`;
    }

    const metaRow = document.createElement("div");
    metaRow.className = "meta-row";

    if (!isUser) {
      metaRow.appendChild(time);
      if (meta.innerHTML) metaRow.appendChild(meta);
      metaRow.appendChild(copyIcon);
    } else {
      metaRow.appendChild(copyIcon);
      if (meta.innerHTML) metaRow.appendChild(meta);
      metaRow.appendChild(time);
    }
    
    row.appendChild(bubble);
    row.appendChild(metaRow);
    messagesDiv.appendChild(row);
    row.scrollIntoView({ behavior: "smooth", block: "end" });

    if (isUser) {
      messageCount++;
      updateSessionInfo();
    }
  }
    
  function showTyping() {
    const t = document.createElement("div");
    t.id = "typing";
    t.className = "message bot";
    t.innerHTML = "<div>Assistant is thinking…</div>";
    messagesDiv.appendChild(t);
    t.scrollIntoView({ behavior: "smooth", block: "end" });
  }

  function hideTyping() {
    const t = document.getElementById("typing");
    if (t) t.remove();
  }

  
  function wrapDownloadCard(card, metadata = {}) {
    const row = document.createElement("div");
    row.className = "msg-row bot";

    const bubble = document.createElement("div");
    bubble.className = "message bot";
    bubble.style.background = "transparent";
    bubble.style.padding = "0";
    bubble.style.maxWidth = "100%";

    bubble.appendChild(card);
    row.appendChild(bubble);

    const metaRow = document.createElement("div");
    metaRow.className = "meta-row";

    const time = document.createElement("div");
    time.className = "msg-time";
    time.textContent = new Date().toLocaleTimeString("en-US", {
        hour: "numeric",
        minute: "2-digit",
    });
    metaRow.appendChild(time);

    // ✅ FIX: Only show response time if valid
    if (metadata.response_time && !isNaN(metadata.response_time)) {
        const rt = document.createElement("span");
        rt.innerHTML = `⚡ ${metadata.response_time.toFixed(2)}s`;
        metaRow.appendChild(rt);
    }

    row.appendChild(metaRow);
    return row;
  }



  // Create chart card for dashboard responses (PNG only)
  function createChartCard(chartBase64, chartId, summary, metadata = {}) {
    const container = document.createElement('div');
    container.className = 'chart-container';
    container.style.cssText = `
        margin: 8px 0;
        padding: 12px;
        background: #ffffff;
        border-radius: 12px;
        box-shadow: 0 2px 8px rgba(0,0,0,0.1);
        max-width: 100%;
    `;

    // Summary text
    const summaryDiv = document.createElement('div');
    summaryDiv.style.cssText = `
        color: #333;
        font-size: 13px;
        line-height: 1.6;
        margin-bottom: 12px;
        padding: 10px;
        background: #eef3f0;
        border-radius: 8px;
        white-space: pre-line;
        font-family: Arial, sans-serif;
    `;
    summaryDiv.textContent = summary;

    // Chart image
    const chartImg = document.createElement('img');
    chartImg.src = `data:image/png;base64,${chartBase64}`;
    chartImg.alt = 'Dashboard Chart';
    chartImg.style.cssText = `
        width: 100%;
        max-width: 100%;
        border-radius: 8px;
        cursor: pointer;
        transition: transform 0.2s ease;
    `;

    // Click to expand
    chartImg.addEventListener('click', () => {
        const newTab = window.open();
        newTab.document.write(`
            <html>
            <head><title>Chiller Dashboard</title></head>
            <body style="margin:0; display:flex; justify-content:center; align-items:center; min-height:100vh; background:#f5f5f5;">
                <img src="data:image/png;base64,${chartBase64}" style="max-width:95%; max-height:95%; object-fit:contain; box-shadow: 0 4px 20px rgba(0,0,0,0.2);">
            </body>
            </html>
        `);
    });

    // Action buttons row
    const actionRow = document.createElement('div');
    actionRow.style.cssText = `
        display: flex;
        justify-content: flex-end;
        align-items: center;
        margin-top: 10px;
        gap: 8px;
    `;

    // Download PNG button
    const downloadBtn = document.createElement('button');
    downloadBtn.innerHTML = 'Download';
    downloadBtn.style.cssText = `
        background: #2E7D32;
        color: white;
        border: none;
        padding: 8px 16px;
        border-radius: 6px;
        cursor: pointer;
        font-size: 12px;
        font-family: Arial, sans-serif;
        transition: all 0.2s ease;
    `;

    downloadBtn.addEventListener('mouseenter', () => {
        downloadBtn.style.background = '#1B5E20';
    });
    downloadBtn.addEventListener('mouseleave', () => {
        downloadBtn.style.background = '#2E7D32';
    });

    downloadBtn.addEventListener('click', async () => {
        try {
            if (chartId) {
                const downloadUrl = `${ACTIVE_CONFIG.BASE_URL}/download_chart/${chartId}?filename=dashboard_chart.png`;
                const response = await fetch(downloadUrl);
                const blob = await response.blob();
                
                const url = window.URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url;
                a.download = 'dashboard_chart.png';
                document.body.appendChild(a);
                a.click();
                document.body.removeChild(a);
                window.URL.revokeObjectURL(url);
            } else if (chartBase64) {
                const link = document.createElement('a');
                link.href = `data:image/png;base64,${chartBase64}`;
                link.download = 'dashboard_chart.png';
                link.click();
            }
        } catch (error) {
            console.error('Download failed:', error);
        }
    });

    // Expand button
    const expandBtn = document.createElement('button');
    expandBtn.innerHTML = 'Expand';
    expandBtn.style.cssText = `
        background: #1565C0;
        color: white;
        border: none;
        padding: 8px 16px;
        border-radius: 6px;
        cursor: pointer;
        font-size: 12px;
        font-family: Arial, sans-serif;
        transition: all 0.2s ease;
    `;

    expandBtn.addEventListener('mouseenter', () => {
        expandBtn.style.background = '#0D47A1';
    });
    expandBtn.addEventListener('mouseleave', () => {
        expandBtn.style.background = '#1565C0';
    });

    expandBtn.addEventListener('click', () => {
        chartImg.click();
    });

    // Copy Summary button
    const copyBtn = document.createElement('button');
    copyBtn.innerHTML = 'Copy';
    copyBtn.style.cssText = `
        background: #757575;
        color: white;
        border: none;
        padding: 8px 16px;
        border-radius: 6px;
        cursor: pointer;
        font-size: 12px;
        font-family: Arial, sans-serif;
        transition: all 0.2s ease;
    `;

    copyBtn.addEventListener('mouseenter', () => {
        copyBtn.style.background = '#616161';
    });
    copyBtn.addEventListener('mouseleave', () => {
        copyBtn.style.background = '#757575';
    });

    copyBtn.addEventListener('click', async () => {
        try {
            await navigator.clipboard.writeText(summary);
            copyBtn.innerHTML = 'Copied!';
            copyBtn.style.background = '#4CAF50';
            setTimeout(() => {
                copyBtn.innerHTML = 'Copy';
                copyBtn.style.background = '#757575';
            }, 2000);
        } catch (error) {
            console.error('Copy failed:', error);
            // Fallback for older browsers
            const textArea = document.createElement('textarea');
            textArea.value = summary;
            document.body.appendChild(textArea);
            textArea.select();
            document.execCommand('copy');
            document.body.removeChild(textArea);
            copyBtn.innerHTML = 'Copied!';
            setTimeout(() => {
                copyBtn.innerHTML = 'Copy';
            }, 2000);
        }
    });

    actionRow.appendChild(copyBtn);
    actionRow.appendChild(expandBtn);
    actionRow.appendChild(downloadBtn);

    container.appendChild(summaryDiv);
    container.appendChild(chartImg);
    container.appendChild(actionRow);

    return container;
  }

  // ✅ NEW: Wrap chart card with message styling
  function wrapChartCard(card, metadata = {}) {
    const row = document.createElement("div");
    row.className = "msg-row bot";

    const bubble = document.createElement("div");
    bubble.className = "message bot";
    bubble.style.background = "transparent";
    bubble.style.padding = "0";
    bubble.style.maxWidth = "100%";
    bubble.style.width = "100%";

    bubble.appendChild(card);
    row.appendChild(bubble);

    const metaRow = document.createElement("div");
    metaRow.className = "meta-row";

    const time = document.createElement("div");
    time.className = "msg-time";
    time.textContent = new Date().toLocaleTimeString("en-US", {
        hour: "numeric",
        minute: "2-digit",
    });
    metaRow.appendChild(time);

    if (metadata.response_time && !isNaN(metadata.response_time)) {
        const rt = document.createElement("span");
        rt.innerHTML = `⚡ ${metadata.response_time.toFixed(2)}s`;
        metaRow.appendChild(rt);
    }

    row.appendChild(metaRow);
    return row;
  }


  async function sendMessage() {
    if (isProcessing) return;
    const text = input.value.trim();
    if (!text) return;

    if (!SELECTED_VERTICAL_ID) {
      addMessage("Session expired. Please login again.", false);
      setTimeout(() => window.location.href = "login.html", 1500);
      return;
    }

    isProcessing = true;
    input.value = "";
    input.disabled = false;
    sendBtn.disabled = true;

    addMessage(text, true);
    showTyping();

    try {
      const res = await fetch(`${ACTIVE_CONFIG.BASE_URL}/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: text,
          session_id: sessionId,
          vertical_id: SELECTED_VERTICAL_ID
        }),
      });
        
      const data = await res.json();
      hideTyping();

      if (res.ok) {
          if (data.session_id) {
              sessionId = data.session_id;
              localStorage.setItem("chatbot_session_id", sessionId);
              updateSessionInfo();
          }
          
          // ✅ NEW: Handle chart/dashboard responses
          if (data.has_chart && data.chart_base64) {
              logging.info(`✅ Chart received: ${data.chart_id}`);
              
              const chartCard = createChartCard(
                  data.chart_base64,
                  data.chart_id,
                  data.response,
                  data
              );
              
              const wrapped = wrapChartCard(chartCard, data);
              messagesDiv.appendChild(wrapped);
              wrapped.scrollIntoView({ behavior: "smooth", block: "end" });
              
              logging.info(`✅ Chart displayed successfully`);
          }
          // Handle Excel/PDF download
          else if (data.download_ready && data.report_id) {
              const downloadCard = createDownloadButton(
                  data.report_id,
                  data.download_filename,
                  data.rows,
                  data.file_size
              );

              const wrapped = wrapDownloadCard(downloadCard, data);
              messagesDiv.appendChild(wrapped);
              wrapped.scrollIntoView({ behavior: "smooth", block: "end" });

              logging.info(`✅ Download button created for: ${data.download_filename}`);
          } 
          // Normal text message
          else {
              addMessage(data.response, false, data);
          }
      } else {
          addMessage(` ${data.error || data.response}`, false);
      }
    } catch (err) {
        hideTyping();
        addMessage("Sorry, something went wrong. Please try again.", false);
        console.error("Chat error:", err);
    } finally {
        isProcessing = false;
        input.disabled = false;
        sendBtn.disabled = false;
        input.focus();
    }
  }


  if (sendBtn && input) {
    sendBtn.addEventListener("click", sendMessage);
    input.addEventListener("keypress", (e) => {
      if (e.key === "Enter") sendMessage();
    });
  }

  if (fileInput) {
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files[0];
      if (!file) return;
      const fd = new FormData();
      fd.append("file", file);
      uploadStatus.textContent = "Uploading…";
      uploadStatus.style.color = "#050505ff";
      try {
        const res = await fetch(`${ACTIVE_CONFIG.BASE_URL}/upload_document`, {
          method: "POST",
          body: fd,
        });
        const data = await res.json();
        if (res.ok) {
          uploadStatus.textContent = `✅ ${data.message}`;
          uploadStatus.style.color = "#28a745";
          addMessage(`📄 Document uploaded! ${data.chunks_count} chunks indexed.`, false);
        } else {
          uploadStatus.textContent = `❌ ${data.error}`;
          uploadStatus.style.color = "#dc3545";
        }
      } catch {
        uploadStatus.textContent = "❌ Upload failed";
        uploadStatus.style.color = "#dc3545";
      }
      fileInput.value = "";
      setTimeout(() => (uploadStatus.textContent = ""), 3000);
    });
  }

  if (logoutBtn) {
    logoutBtn.addEventListener("click", () => {
      localStorage.removeItem("loggedIn");
      localStorage.removeItem("chatbot_session_id");
      localStorage.removeItem("vertical_id");
      localStorage.removeItem("vertical_name");
      localStorage.removeItem("username");
      
      setTimeout(() => {
        window.location.href = "login.html";
      }, 100);
    });
  }

  initSession();

  let inactiveTimer, warningTimer;
  const INACTIVE_TIMER = 5 * 60 * 1000;
  const WARNING_TIMER = INACTIVE_TIMER - 3000;

  function resetInactiveTimer() {
    clearTimeout(inactiveTimer);
    clearTimeout(warningTimer);

    warningTimer = setTimeout(() => {
      alert("You will be logged out soon due to inactivity");
    }, WARNING_TIMER);

    inactiveTimer = setTimeout(() => {
      localStorage.removeItem("loggedIn");
      localStorage.removeItem("chatbot_session_id");
      window.location.href = "login.html";
    }, INACTIVE_TIMER);
  }

  ["mousemove", "keydown", "click", "scroll", "touchstart"].forEach(evt => {
    window.addEventListener(evt, resetInactiveTimer);
  });
    
  resetInactiveTimer();
});


function createDownloadButton(reportId, fileName, rows, fileSize) {
    const container = document.createElement('div');
    container.className = 'download-container';
    container.style.cssText = `
        margin: 8px 0;
        padding: 12px 7px;
        background: #eef3f0;
        border-radius: 8px;
        display: flex;
        align-items: center;
        justify-content: space-between;
        max-width: 350px;
        animation: fadeIn 0.3s ease;
    `;
    
    const info = document.createElement('div');
    info.style.cssText = 'color: #423e3e; flex: 1; font-size: 13px; line-height: 1.4;';
    info.innerHTML = `
        <div style="font-weight: 500;">${fileName}</div>
        <div style="font-size: 11px; opacity: 0.9; margin-top: 2px;">${rows} rows • ${fileSize}</div>
    `;
    
    const downloadIcon = document.createElement('span');
    downloadIcon.className = 'material-symbols-light--download-sharp';
    downloadIcon.innerHTML = '<span class="iconify" data-icon="material-symbols:download" style="font-size: 24px;"></span>';
    downloadIcon.style.cssText = `
        font-size: 28px;
        color: #423e3e;
        cursor: pointer;
        padding: 8px;
        border-radius: 50%;
        transition: all 0.2s ease;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        background: rgba(255, 255, 255, 0.2);
    `;

    downloadIcon.addEventListener('mouseenter', () => {
        downloadIcon.style.background = 'rgba(152, 152, 152, 0.3)';
        downloadIcon.style.transform = 'scale(1.1)';
    });
    
    downloadIcon.addEventListener('mouseleave', () => {
        downloadIcon.style.background = '#eef3f0';
        downloadIcon.style.transform = 'scale(1)';
    });
    
    downloadIcon.addEventListener('click', async (e) => {
        e.preventDefault();
        const downloadUrl = `${ACTIVE_CONFIG.BASE_URL}/download_excel/${reportId}?filename=${encodeURIComponent(fileName)}`;
        
        try {
            downloadIcon.style.opacity = '0.5';
            downloadIcon.style.cursor = 'wait';
            
            const response = await fetch(downloadUrl);
            const blob = await response.blob();
            
            const url = window.URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = fileName;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            window.URL.revokeObjectURL(url);
            
            console.log(`✅ Downloaded: ${fileName}`);
            
            downloadIcon.style.opacity = '1';
            downloadIcon.style.cursor = 'pointer';
            
        } catch (error) {
            console.error('❌ Download failed:', error);
            alert('Download failed. Please try again.');
            
            downloadIcon.style.opacity = '1';
            downloadIcon.style.cursor = 'pointer';
        }
    });
    
    container.appendChild(info);
    container.appendChild(downloadIcon);
    
    return container;
}


if (!document.getElementById('download-animations')) {
    const style = document.createElement('style');
    style.id = 'download-animations';
    style.textContent = `
        @keyframes slideIn {
            from {
                opacity: 0;
                transform: translateY(15px);
            }
            to {
                opacity: 1;
                transform: translateY(0);
            }
        }
        
        @keyframes fadeIn {
            from {
                opacity: 0;
            }
            to {
                opacity: 1;
            }
        }
        
        .download-container:hover {
            box-shadow: 0 6px 16px rgba(0, 0, 0, 0.2) !important;
            transform: translateY(-3px);
        }
        
        .excel-download-btn:active:not(:disabled) {
            transform: scale(0.95) !important;
        }
        
        .chart-container {
            animation: fadeIn 0.3s ease;
        }
        
        .chart-container img {
            box-shadow: 0 2px 8px rgba(0,0,0,0.1);
        }
    `;
    document.head.appendChild(style);
}

async function onVerticalChange(verticalId) {
    const response = await fetch('/load_devices', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ vertical_id: verticalId })
    });
    const data = await response.json();
    console.log("Devices loaded:", data.devices);
}


const logging = {
    info: (msg) => console.log(`[INFO] ${msg}`),
    error: (msg) => console.error(`[ERROR] ${msg}`),
    warn: (msg) => console.warn(`[WARN] ${msg}`)
};