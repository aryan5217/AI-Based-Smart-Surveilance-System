import '@testing-library/jest-dom/vitest';

const memoryStorage = new Map<string, string>();
const storagePolyfill: Storage = {
  get length() {
    return memoryStorage.size;
  },
  clear() {
    memoryStorage.clear();
  },
  getItem(key: string) {
    return memoryStorage.has(key) ? (memoryStorage.get(key) ?? null) : null;
  },
  key(index: number) {
    return Array.from(memoryStorage.keys())[index] ?? null;
  },
  removeItem(key: string) {
    memoryStorage.delete(key);
  },
  setItem(key: string, value: string) {
    memoryStorage.set(key, String(value));
  },
};

Object.defineProperty(window, 'localStorage', {
  value: storagePolyfill,
  configurable: true,
});

if (typeof URL.createObjectURL !== 'function') {
  URL.createObjectURL = () => 'blob:sentinel-test';
}
if (typeof URL.revokeObjectURL !== 'function') {
  URL.revokeObjectURL = () => {};
}
