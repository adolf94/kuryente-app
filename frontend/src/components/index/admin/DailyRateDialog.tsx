import { useEffect, useState } from 'react'
import { Button, Dialog, DialogActions, DialogContent, DialogContentText, DialogTitle, TextField } from '@mui/material'
import numeral from 'numeral'

interface DailyRateDialogProps {
    open: boolean
    suggestedRate?: number | null
    title?: string
    description?: string
    busy?: boolean
    onClose: () => void
    onConfirm: (rate: number) => void
}

// Editable prompt shown before a new daily rate is applied
// (bill generation, or editing the global rate from System Controls).
export default function DailyRateDialog({ open, suggestedRate, title = "New Daily Rate", description, busy, onClose, onConfirm }: DailyRateDialogProps) {
    const [rate, setRate] = useState("")

    useEffect(() => {
        if (open) setRate(suggestedRate != null ? String(suggestedRate) : "")
    }, [open, suggestedRate])

    const parsed = Number.parseFloat(rate)
    const submitable = Number.isFinite(parsed) && parsed > 0

    return (
        <Dialog open={open} onClose={onClose} maxWidth="xs" fullWidth>
            <DialogTitle>{title}</DialogTitle>
            <DialogContent>
                <DialogContentText>
                    {description || `Computed daily rate: ${suggestedRate != null ? `₱${numeral(suggestedRate).format("0,0.00")} / day` : "—"}. You can edit it before it is applied.`}
                </DialogContentText>
                <TextField
                    autoFocus
                    margin="normal"
                    label="Daily Rate"
                    type="number"
                    fullWidth
                    size="small"
                    value={rate}
                    onChange={(evt: React.ChangeEvent<HTMLInputElement>) => setRate(evt.target.value)}
                    slotProps={{ inputLabel: { shrink: true } }}
                />
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose}>Cancel</Button>
                <Button variant="contained" disabled={!submitable || busy} onClick={() => onConfirm(parsed)}>Apply</Button>
            </DialogActions>
        </Dialog>
    )
}
