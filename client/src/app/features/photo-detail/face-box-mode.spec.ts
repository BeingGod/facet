import { PHOTO_BOXES_KEY, readPhotoBoxesShown, writePhotoBoxesShown } from './face-box-mode';

function memoryStorage(initial: Record<string, string> = {}): Storage {
  const data = new Map(Object.entries(initial));
  return {
    get length() { return data.size; },
    clear: () => data.clear(),
    getItem: (k: string) => data.get(k) ?? null,
    key: (i: number) => [...data.keys()][i] ?? null,
    removeItem: (k: string) => { data.delete(k); },
    setItem: (k: string, v: string) => { data.set(k, v); },
  };
}

describe('photo boxes preference', () => {
  it('hides the boxes by default', () => {
    expect(readPhotoBoxesShown(memoryStorage())).toBe(false);
    expect(readPhotoBoxesShown(memoryStorage({ [PHOTO_BOXES_KEY]: 'junk' }))).toBe(false);
    expect(readPhotoBoxesShown(null)).toBe(false);
  });

  it('remembers the choice', () => {
    const storage = memoryStorage();
    writePhotoBoxesShown(true, storage);
    expect(storage.getItem(PHOTO_BOXES_KEY)).toBe('on');
    expect(readPhotoBoxesShown(storage)).toBe(true);
    writePhotoBoxesShown(false, storage);
    expect(readPhotoBoxesShown(storage)).toBe(false);
  });
});
