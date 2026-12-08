import { bucketWorldId, partitionByWorld, worldBadge } from './worldScope';

/**
 * Crossover gate for scoped pickers (chat/story context panels).
 *
 * An item from another real world may be used here only behind an explicit
 * crossover grant (backend enforces it with a 400 naming the owning world).
 * This helper turns that hard failure into a consented grant: same-world and
 * shared items pass straight through; a foreign item asks first, grants on
 * confirmation, and only then reports "proceed". Returns true when the
 * caller's save may continue.
 *
 * `confirm` is the confirmationStore's async confirm; `grant` is an async fn
 * taking `{source_world_id, target_world_id}`.
 */
export async function ensureCrossover({ item, scopeWorldId, worlds = [], confirm, grant }) {
    if (!item || !scopeWorldId) return true;
    const bucketId = bucketWorldId(worlds);
    const { foreign } = partitionByWorld([item], scopeWorldId, bucketId);
    if (foreign.length === 0) return true;

    const ownerName = worldBadge(item, worlds, bucketId);
    const itemName = item.name || item.title || 'This item';
    const accepted = await confirm({
        title: 'Crossover needed',
        message: `'${itemName}' belongs to '${ownerName}'. Grant a crossover so ${ownerName} content can be used here?`,
        confirmText: 'Grant crossover',
        cancelText: 'Cancel',
    });
    if (!accepted) return false;
    await grant({ source_world_id: item.world_id, target_world_id: scopeWorldId });
    return true;
}
