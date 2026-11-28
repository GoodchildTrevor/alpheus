// Drag and drop of a channel in the sidebar: from the list onto a folder, between folders,
// or out of a folder back to the other sources.

// Data type of a dragged channel; the drop targets ignore every other drag (text, files).
export const SOURCE_DRAG_TYPE = 'application/x-alpheus-source'

export interface SourceDrag {
  sourceId: number
  // Folder the channel was listed under when the drag started; null in the other sources.
  fromFolderId: number | null
}

// During "dragover" the data cannot be read yet, only its types.
export function isSourceDrag(event: DragEvent): boolean {
  return Array.from(event.dataTransfer?.types ?? []).includes(SOURCE_DRAG_TYPE)
}

export function readSourceDrag(event: DragEvent): SourceDrag | null {
  const text = event.dataTransfer?.getData(SOURCE_DRAG_TYPE)
  if (!text) return null
  try {
    const value = JSON.parse(text) as Partial<SourceDrag>
    if (!Number.isInteger(value.sourceId)) return null
    const fromFolderId = Number.isInteger(value.fromFolderId) ? value.fromFolderId as number : null
    return { sourceId: value.sourceId as number, fromFolderId }
  }
  catch {
    return null
  }
}

// Ctrl (Cmd on a Mac) while dropping copies the channel: it also stays in its old folder.
export function isCopyDrop(event: DragEvent): boolean {
  return event.ctrlKey || event.metaKey
}
