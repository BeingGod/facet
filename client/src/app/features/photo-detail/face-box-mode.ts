/**
 * How the photo page draws face boxes: ``off`` draws none and makes the face layer
 * inert, ``hover`` shows them under the pointer or keyboard focus, ``always`` keeps
 * them shown.
 */
export type FaceBoxMode = 'off' | 'hover' | 'always';

/** Whether the photo page draws its face and object boxes, remembered per browser. */
export const PHOTO_BOXES_KEY = 'facet_photo_boxes';

/** The remembered choice; the boxes stay hidden until the user shows them. */
export function readPhotoBoxesShown(storage: Storage | null = safeStorage()): boolean {
  try {
    return storage?.getItem(PHOTO_BOXES_KEY) === 'on';
  } catch {
    return false;
  }
}

export function writePhotoBoxesShown(shown: boolean, storage: Storage | null = safeStorage()): void {
  try {
    storage?.setItem(PHOTO_BOXES_KEY, shown ? 'on' : 'off');
  } catch {
    // private window or blocked storage: the choice lasts for this page only
  }
}

function safeStorage(): Storage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;
  }
}
