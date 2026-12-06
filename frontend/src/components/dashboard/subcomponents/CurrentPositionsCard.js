import React, { useState } from 'react';
import {
  Paper,
  Typography,
  TableContainer,
  Table,
  TableHead,
  TableRow,
  TableCell,
  TableBody,
  Chip,
  Button,
  Skeleton,
  Box,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogContentText,
  DialogActions,
  Tooltip,
  Alert,
  Snackbar,
  useTheme,
} from '@mui/material';
import CurrencyExchangeIcon from '@mui/icons-material/CurrencyExchange';
import AccessTimeIcon from '@mui/icons-material/AccessTime';

const fmt = (n, digits = 2) =>
  n != null ? `$${Number(n).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })}` : '—';

const fmtPct = (n) =>
  n != null ? `${Number(n) >= 0 ? '+' : ''}${Number(n).toFixed(2)}%` : '—';

const PnlCell = ({ value, pct }) => {
  const theme = useTheme();
  if (value == null) {
    return <TableCell sx={{ color: theme.palette.text.secondary }}>—</TableCell>;
  }
  const positive = Number(value) >= 0;
  const color = positive ? theme.palette.success.main : theme.palette.error.main;
  return (
    <TableCell>
      <Box sx={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-start' }}>
        <Typography variant="body2" sx={{ color, fontWeight: 600 }}>
          {fmt(value)}
        </Typography>
        <Typography variant="caption" sx={{ color }}>
          {fmtPct(pct)}
        </Typography>
      </Box>
    </TableCell>
  );
};

const CurrentPositionsCard = ({
  positions = [],
  loading = false,
  onLiquidate,
  isWithinMarketHours = true,
}) => {
  const theme = useTheme();
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [selected, setSelected] = useState(null);
  const [liquidating, setLiquidating] = useState(false);
  const [snackbar, setSnackbar] = useState({ open: false, message: '', severity: 'success' });

  const handleLiquidateClick = (position) => {
    setSelected(position);
    setConfirmOpen(true);
  };

  const handleConfirm = async () => {
    if (!selected || !onLiquidate) return;
    setLiquidating(true);
    try {
      const result = await onLiquidate(selected.symbol, selected.strategy_id);
      setConfirmOpen(false);
      const pnlLabel =
        result?.pnl != null
          ? ` P&L: ${Number(result.pnl) >= 0 ? '+' : ''}$${Number(result.pnl).toFixed(2)}`
          : '';
      setSnackbar({
        open: true,
        message: `${selected.symbol} liquidated at $${Number(result?.fill_price || 0).toFixed(2)}.${pnlLabel}`,
        severity: 'success',
      });
    } catch (err) {
      setSnackbar({ open: true, message: err.message || 'Liquidation failed.', severity: 'error' });
    } finally {
      setLiquidating(false);
      setSelected(null);
    }
  };

  const handleCancel = () => {
    setConfirmOpen(false);
    setSelected(null);
  };

  const skeletonRows = [1, 2, 3];

  return (
    <>
      <Paper sx={{ p: 3, borderRadius: 2, mb: 3 }}>
        <Typography variant="h6" gutterBottom>
          Current Positions
        </Typography>

        {loading ? (
          <TableContainer>
            <Table size="small">
              <TableHead>
                <TableRow>
                  {['Symbol', 'Strategy', 'Qty', 'Avg Entry', 'Current', 'Unrealized P&L', ''].map((h) => (
                    <TableCell key={h}>{h}</TableCell>
                  ))}
                </TableRow>
              </TableHead>
              <TableBody>
                {skeletonRows.map((r) => (
                  <TableRow key={r}>
                    {skeletonRows.concat([1, 2, 3, 4]).map((c) => (
                      <TableCell key={c}><Skeleton variant="text" /></TableCell>
                    ))}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
        ) : positions.length === 0 ? (
          <Box sx={{ textAlign: 'center', py: 4, color: theme.palette.text.secondary }}>
            <CurrencyExchangeIcon sx={{ fontSize: 40, mb: 1, opacity: 0.4 }} />
            <Typography variant="body2">No open positions</Typography>
          </Box>
        ) : (
          <TableContainer>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>Symbol</TableCell>
                  <TableCell>Strategy</TableCell>
                  <TableCell align="right">Qty</TableCell>
                  <TableCell align="right">Avg Entry</TableCell>
                  <TableCell align="right">Current</TableCell>
                  <TableCell>Unrealized P&amp;L</TableCell>
                  <TableCell />
                </TableRow>
              </TableHead>
              <TableBody>
                {positions.map((pos, idx) => {
                  const isCrypto = pos.asset_type === 'crypto';
                  const canLiquidate = isCrypto || isWithinMarketHours;
                  const qty = Number(pos.quantity || 0);

                  return (
                    <TableRow
                      key={pos.lot_id || idx}
                      hover
                      sx={{ '&:last-child td': { borderBottom: 0 } }}
                    >
                      <TableCell>
                        <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75 }}>
                          <Typography variant="body2" fontWeight={600}>
                            {pos.symbol}
                          </Typography>
                          <Chip
                            label={isCrypto ? 'Crypto' : 'Stock'}
                            size="small"
                            color={isCrypto ? 'secondary' : 'default'}
                            sx={{ height: 18, fontSize: '0.65rem' }}
                          />
                        </Box>
                      </TableCell>
                      <TableCell>
                        <Typography
                          variant="body2"
                          sx={{
                            maxWidth: 140,
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            whiteSpace: 'nowrap',
                          }}
                          title={pos.strategy_name}
                        >
                          {pos.strategy_name}
                        </Typography>
                      </TableCell>
                      <TableCell align="right">
                        <Typography variant="body2">
                          {qty % 1 === 0 ? qty.toLocaleString() : qty.toFixed(6)}
                        </Typography>
                      </TableCell>
                      <TableCell align="right">
                        <Typography variant="body2">{fmt(pos.entry_price)}</Typography>
                      </TableCell>
                      <TableCell align="right">
                        <Typography
                          variant="body2"
                          sx={{ color: pos.current_price == null ? theme.palette.text.secondary : 'inherit' }}
                        >
                          {fmt(pos.current_price)}
                        </Typography>
                      </TableCell>
                      <PnlCell value={pos.unrealized_pnl} pct={pos.unrealized_pnl_pct} />
                      <TableCell align="right">
                        {canLiquidate ? (
                          <Button
                            size="small"
                            variant="outlined"
                            color="error"
                            onClick={() => handleLiquidateClick(pos)}
                          >
                            Liquidate
                          </Button>
                        ) : (
                          <Tooltip
                            title={
                              <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                                <AccessTimeIcon fontSize="small" />
                                Market closed — available Mon–Fri 9:30 AM–4:00 PM ET
                              </Box>
                            }
                            arrow
                          >
                            <span>
                              <Button size="small" variant="outlined" color="error" disabled>
                                Liquidate
                              </Button>
                            </span>
                          </Tooltip>
                        )}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </TableContainer>
        )}
      </Paper>

      {/* Confirmation Dialog */}
      <Dialog open={confirmOpen} onClose={handleCancel} maxWidth="xs" fullWidth>
        <DialogTitle>Liquidate {selected?.symbol}?</DialogTitle>
        <DialogContent>
          <DialogContentText>
            This will close your entire{' '}
            <strong>{selected?.symbol}</strong> position (
            {selected ? Number(selected.quantity).toFixed(selected?.asset_type === 'crypto' ? 6 : 2) : ''}{' '}
            units) at the current market price.
          </DialogContentText>
          {selected?.unrealized_pnl != null && (
            <Box sx={{ mt: 1 }}>
              <DialogContentText>
                Estimated P&amp;L:{' '}
                <strong
                  style={{
                    color:
                      Number(selected.unrealized_pnl) >= 0
                        ? theme.palette.success.main
                        : theme.palette.error.main,
                  }}
                >
                  {Number(selected.unrealized_pnl) >= 0 ? '+' : ''}
                  {fmt(selected.unrealized_pnl)} ({fmtPct(selected.unrealized_pnl_pct)})
                </strong>
              </DialogContentText>
            </Box>
          )}
          <Alert severity="info" sx={{ mt: 2, fontSize: '0.8rem' }}>
            The managing strategy will continue running and may re-enter this position on the next signal cycle.
          </Alert>
        </DialogContent>
        <DialogActions>
          <Button onClick={handleCancel} disabled={liquidating}>
            Cancel
          </Button>
          <Button
            onClick={handleConfirm}
            color="error"
            variant="contained"
            disabled={liquidating}
          >
            {liquidating ? 'Liquidating…' : 'Confirm Liquidate'}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Result Snackbar */}
      <Snackbar
        open={snackbar.open}
        autoHideDuration={6000}
        onClose={() => setSnackbar((s) => ({ ...s, open: false }))}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      >
        <Alert
          onClose={() => setSnackbar((s) => ({ ...s, open: false }))}
          severity={snackbar.severity}
          sx={{ width: '100%' }}
        >
          {snackbar.message}
        </Alert>
      </Snackbar>
    </>
  );
};

export default CurrentPositionsCard;
