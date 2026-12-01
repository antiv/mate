/**
 * Shared server control functions for MATE Dashboard
 * Handles ADK server start/stop/restart operations
 */

// Server control functions
async function refreshSystemStatus() {
    try {
        const response = await fetch('/dashboard/api/server/status', {
            credentials: 'same-origin'
        });
        const status = await response.json();
        updateServerStatus(status);
    } catch (error) {
        console.error('Error checking server status:', error);
        updateServerStatus({status: 'error', message: 'Failed to check status'});
    }
}

function updateServerStatus(status) {
    // The header's status pill (base.html)
    const indicator = document.getElementById('adkStatusIndicator');
    const statusText = document.getElementById('adkStatusText');
    const startBtn = document.getElementById('startAdkBtn');
    const stopBtn = document.getElementById('stopAdkBtn');
    const restartBtn = document.getElementById('restartAdkBtn');

    // Framework label (ADK / LangGraph) comes from the status payload
    const framework = status.framework_label || 'ADK';
    const running = status.status === 'running';

    if (indicator) indicator.className = 'm-dot ' + (running ? 'is-ok' : 'is-bad');
    if (statusText) {
        statusText.textContent = `${framework} ${running ? 'Online' : 'Offline'}`;
        statusText.className = running ? 'm-tone-success' : 'm-tone-danger';
    }
    if (startBtn) startBtn.hidden = running;
    if (stopBtn) stopBtn.hidden = !running;
    if (restartBtn) restartBtn.hidden = !running;
}

async function controlAdkServer(action) {
    const actionBtn = document.getElementById(`${action}AdkBtn`);
    const originalText = actionBtn.innerHTML;
    
    // Show loading state
    actionBtn.disabled = true;
    actionBtn.innerHTML = '<i class="fas fa-spinner fa-spin" aria-hidden="true"></i> Processing...';
    
    try {
        const response = await fetch(`/dashboard/api/server/${action}`, {
            method: 'POST',
            credentials: 'same-origin'
        });
        
        const result = await response.json();
        
        if (result.success) {
            showNotification(result.message);
            // Refresh status after a brief delay
            setTimeout(refreshSystemStatus, 1000);
        } else {
            showNotification(result.message, 'error');
        }
    } catch (error) {
        showNotification(`Error ${action}ing server`, 'error');
    } finally {
        // Reset button
        actionBtn.disabled = false;
        actionBtn.innerHTML = originalText;
    }
}

// Initialize server status check when page loads
function initServerControl() {
    refreshSystemStatus();
    
    // Auto-refresh server status every 30 seconds
    setInterval(refreshSystemStatus, 30000);
}
