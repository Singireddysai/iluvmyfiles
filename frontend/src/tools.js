// The tool picker and upload panel use this shared list of API values and labels.
import { AudioLines, FileSpreadsheet, FileText, Maximize, Minimize2, Sheet } from 'lucide-react';

export const tools = [
  {
    id: 'pdf-to-text',
    name: 'PDF to text',
    description: 'Extract selectable text from PDFs and save it as a plain text file.',
    formats: ['.pdf'],
    output: 'TXT',
    Icon: FileText,
  },
  {
    id: 'csv-to-excel',
    name: 'CSV to Excel',
    description: 'Convert CSV files into Excel workbooks while keeping cell text intact.',
    formats: ['.csv'],
    output: 'XLSX',
    Icon: FileSpreadsheet,
  },
  {
    id: 'excel-to-csv',
    name: 'Excel to CSV',
    description: 'Export every worksheet as CSV. Multi-sheet workbooks download as a ZIP.',
    formats: ['.xlsx'],
    output: 'CSV or ZIP',
    Icon: Sheet,
  },
  {
    id: 'image-resize',
    name: 'Resize images',
    description: 'Fit images within a maximum width and height while keeping their proportions.',
    formats: ['.jpg', '.jpeg', '.png', '.webp'],
    output: 'Original format',
    Icon: Maximize,
  },
  {
    id: 'image-compress',
    name: 'Compress images',
    description: 'Reduce image file size. PNG compression is lossless.',
    formats: ['.jpg', '.jpeg', '.png', '.webp'],
    output: 'Original format',
    Icon: Minimize2,
  },
  {
    id: 'audio-to-text',
    name: 'Transcribe audio',
    description: 'Turn speech into text on this laptop. The first job downloads the speech model.',
    formats: ['.wav', '.mp3', '.m4a', '.flac', '.ogg'],
    output: 'TXT',
    Icon: AudioLines,
  },
];

export const terminalStates = new Set(['completed', 'partial', 'failed', 'interrupted']);

export const statusLabels = {
  queued: 'Queued',
  running: 'Processing',
  completed: 'Complete',
  partial: 'Partially complete',
  failed: 'Failed',
  interrupted: 'Interrupted',
};

/** Resolve an API operation ID when a history entry needs its human-facing title or icon. */
export function findTool(id) {
  return tools.find(
    /* Match the backend's stable operation ID rather than the displayed label. */
    (tool) => tool.id === id,
  );
}

/** Format the exact API byte count for upload rows and output-size comparisons. */
export function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}
