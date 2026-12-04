import { safeSetItem } from './safeStorage';

export const SETUP_COMPLETE_KEY = 'tnhfantasy_setup_complete';

export function isSetupComplete() {
    try {
        return JSON.parse(localStorage.getItem(SETUP_COMPLETE_KEY)) === true;
    } catch {
        return false;
    }
}

export function markSetupComplete() {
    // The onboarding finish/dismiss path calls this after the user clicked
    // Finish; a throw here (private mode, quota) must not abort the close.
    safeSetItem(SETUP_COMPLETE_KEY, JSON.stringify(true));
}