import React, { useState } from 'react';
import {
  Box,
  Typography,
  Paper,
  Alert,
  IconButton,
  Tooltip,
  Snackbar,
  useTheme
} from '@mui/material';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import DownloadIcon from '@mui/icons-material/Download';
import { useTradingMode } from '../../../context/DeployedStrategyContext';
import LogRenderer from '../logs/LogRenderer';

const formatLogsAsText = (logs) =>
  logs
    .map((log) => {
      const ts = log.timestamp ? new Date(log.timestamp).toISOString() : '';
      const level = log.level || log.event_type || 'INFO';
      const msg =
        typeof log.message === 'string'
          ? log.message
          : JSON.stringify(log.data || log);
      return `${ts} [${level}] ${msg}`.trim();
    })
    .join('\n');

const TradingLogs = ({ mode = 'paper' }) => {
  const theme = useTheme();
  const [copied, setCopied] = useState(false);

  const {
    logs,
    socketError
  } = useTradingMode(mode);

  const handleCopy = async () => {
    if (!logs || logs.length === 0) return;
    try {
      await navigator.clipboard.writeText(formatLogsAsText(logs));
      setCopied(true);
    } catch (err) {
      console.error('Failed to copy logs:', err);
    }
  };

  const handleDownload = () => {
    if (!logs || logs.length === 0) return;
    const text = formatLogsAsText(logs);
    const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `trading-logs-${mode}-${new Date().toISOString().slice(0, 19).replace(/:/g, '-')}.txt`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  };

  return (
    <Paper sx={{ p: 2, height: 400, display: 'flex', flexDirection: 'column' }}>
      <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', mb: 1 }}>
        <Typography variant="h6">Trading Logs</Typography>
        <Box sx={{ display: 'flex', gap: 0.5 }}>
          <Tooltip title="Copy logs">
            <span>
              <IconButton size="small" onClick={handleCopy} disabled={!logs || logs.length === 0}>
                <ContentCopyIcon fontSize="small" />
              </IconButton>
            </span>
          </Tooltip>
          <Tooltip title="Download logs">
            <span>
              <IconButton size="small" onClick={handleDownload} disabled={!logs || logs.length === 0}>
                <DownloadIcon fontSize="small" />
              </IconButton>
            </span>
          </Tooltip>
        </Box>
      </Box>
      <Box 
        sx={{ 
          flexGrow: 1, 
          overflow: 'auto', 
          border: `1px solid ${theme.palette.divider}`, 
          borderRadius: 1, 
          p: 1, 
          backgroundColor: theme.palette.background.default 
        }}
      >
        {socketError && <Alert severity="error">{socketError}</Alert>}
        {logs.map((log, index) => (
          <LogRenderer key={index} log={log} index={index} />
        ))}
        {logs.length === 0 && !socketError && (
          <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%', color: theme.palette.text.secondary }}>
            Waiting for logs...
          </Box>
        )}
      </Box>
      <Snackbar
        open={copied}
        autoHideDuration={2000}
        onClose={() => setCopied(false)}
        message="Logs copied to clipboard"
      />
    </Paper>
  );
};

export default TradingLogs;
