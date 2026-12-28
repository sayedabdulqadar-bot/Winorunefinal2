# Error Buttons
6-8 error buttons (server_down, db_timeout, high_error_rate, memory_leak, slow_response, suspicious_ip, etc.)
Clicking a button creates a new incident via backend
In YOLO mode, trigger auto resolution; in Plan/Approval modes, do not execute automatically
Realtime view: incident ID, status updates, stream agent logs (SSE)
Report downloads (JSON + Markdown) work without relying on missing 'incident_reports' table
Dashboard does not rely on missing `dashboard_incidents` table
