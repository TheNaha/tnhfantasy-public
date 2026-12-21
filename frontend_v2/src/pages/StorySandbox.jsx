import React, { useState, useRef, useEffect, useCallback, useMemo } from 'react';
import { AnimatePresence } from 'framer-motion';
import { useLocation, useParams, useNavigate } from 'react-router-dom';
import { BookOpen, Edit3, Layers, Compass, Users, Sparkles, GitBranch } from 'lucide-react';
import clsx from 'clsx';
import toast from 'react-hot-toast';
import { useStories, useStory, useStoryChapters, useCreateStory, useCreateChapter, useContinueChapter, useBranchChapter, useAddStoryBeat, useLorebooks, useCharacters, useLocations, useDeleteStory, useDeleteChapter, useUpdateChapter, useUpdateStory, useIllustrateChapter, useLLMAvailableModels, useLLMDefaultProvider, useStoryImages, useUpdateCharacter, useParseStory, usePublishStory, useNarrateChapter, useReorderChapters, useStoryAiAction, useRetryLastContinuation, useSelectStoryBeatAlternate,
    useUpdateStoryBeat, useDeleteStoryBeat, useChapterRevisions, useCreateChapterRevision, useRestoreChapterRevision, useScenarios, useStartChatFromStory, useDiscoverWorldbuilding } from '../hooks/useWorldVault';
import { useLLMJobResult, awaitJobText } from '../hooks/useLLMJobResult';

import { useQueryClient } from '@tanstack/react-query';
import { useStoryStreaming } from '../hooks/useStoryStreaming';
import EmptyState from '../components/EmptyState';
import { useConfirmation } from '../store/confirmationStore';
import { useCollections } from '../hooks/useCollections';
import { addImagesToCollection } from '../api/collectionsApi';
import { chronicleApi } from '../api/chronicleApi';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';
import { resolveWorldMood } from '../utils/worldMood';
import PlayShell from '../components/workspace/PlayShell';
import BottomTabBar from '../components/BottomTabBar';
import StorySidebar from '../components/story/StorySidebar';
import ChapterSidebar from '../components/story/ChapterSidebar';
import StoryHeader from '../components/story/StoryHeader';
import StoryEditor from '../components/story/StoryEditor';
import StoryChapterArtBanner from '../components/story/StoryChapterArtBanner';
import StoryDirectorDeck from '../components/story/StoryDirectorDeck';
import StoryBeatsPanel from '../components/story/StoryBeatsPanel';
import StoryActionBar from '../components/story/StoryActionBar';
import ExportModal from '../components/story/ExportModal';
import StoryContextPanel from '../components/story/StoryContextPanel';
import EnterWorldModal from '../components/chat/EnterWorldModal';
import { useWorlds } from '../hooks/useWorlds';
import { usePersonas } from '../hooks/usePersonas';
import { warnIfWorldIgnored, WORLD_IGNORED_MESSAGE } from '../utils/worldLinkWarning';
import { copyToClipboard } from '../utils/clipboard';
import IllustrateModal from '../components/story/IllustrateModal';
import StoryActionModal from '../components/story/StoryActionModal';
import ChapterRevisionsModal from '../components/story/ChapterRevisionsModal';
import StoryGalleryModal from '../components/story/StoryGalleryModal';
import ParseStoryModal from '../components/story/ParseStoryModal';
import { CharacterModal } from '../components/characters/CharacterModal';
import { LorebookModal } from '../components/story/LorebookModal';
import { LocationModal } from '../components/story/LocationModal';
import WorldDiscoveryDrawer from '../components/story/WorldDiscoveryDrawer';

import InspectorShell from '../components/common/InspectorShell';

/**
 * Story writes append timeline commits on the backend; every chapters
 * invalidation must travel with the story's spine key or an open spine
 * stays stale until remount.
 */
function invalidateStoryChaptersAndTimeline(queryClient, storyId) {
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES, storyId, 'chapters') });
    queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES, storyId, 'timeline') });
}

export default function StorySandbox() {
    // Default the context panel closed below 1600px so the Story Editor gets ~75%+
    // of the screen width and never squeezes into a 4-column crush at 1440px.
    const [isPanelOpen, setIsPanelOpenRaw] = useState(() => typeof window !== 'undefined' && window.innerWidth >= 1600);
    const [storiesCollapsed, setStoriesCollapsedRaw] = useState(false);
    const [focusMode, setFocusMode] = useState(false);
    const [sidebarWidth, setSidebarWidth] = useState(() => {
        try {
            const v = Number(localStorage.getItem('tnh_story_sidebar_w'));
            return Number.isFinite(v) && v >= 220 && v <= 420 ? v : 260;
        } catch { return 260; }
    });
    const [inspectorWidth, setInspectorWidth] = useState(() => {
        try {
            const v = Number(localStorage.getItem('tnh_story_inspector_w'));
            return Number.isFinite(v) && v >= 280 && v <= 580 ? v : 360;
        } catch { return 360; }
    });
    const [readingWidth, setReadingWidth] = useState(() => {
        try { return localStorage.getItem('tnh_story_width') || 'standard'; } catch { return 'standard'; }
    });
    const [fontSize, setFontSize] = useState(() => {
        try { return localStorage.getItem('tnh_story_font_size') || 'md'; } catch { return 'md'; }
    });
    const [fontFamily, setFontFamily] = useState(() => {
        try { return localStorage.getItem('tnh_story_font_family') || 'serif'; } catch { return 'serif'; }
    });
    const [artCollapsed, setArtCollapsed] = useState(() => {
        try { return localStorage.getItem('tnh_story_art_collapsed') === 'true'; } catch { return false; }
    });
    const [saveStatus, setSaveStatus] = useState('saved'); // 'saved' | 'dirty' | 'saving'
    const [showDirectorDeck, setShowDirectorDeck] = useState(false);
    const [storyInspectorTab, setStoryInspectorTab] = useState('state'); // 'state' | 'cast' | 'ai' | 'timeline'

    useEffect(() => { try { localStorage.setItem('tnh_story_sidebar_w', String(sidebarWidth)); } catch { /* ignore */ } }, [sidebarWidth]);
    useEffect(() => { try { localStorage.setItem('tnh_story_inspector_w', String(inspectorWidth)); } catch { /* ignore */ } }, [inspectorWidth]);
    useEffect(() => { try { localStorage.setItem('tnh_story_width', readingWidth); } catch { /* ignore */ } }, [readingWidth]);
    useEffect(() => { try { localStorage.setItem('tnh_story_font_size', fontSize); } catch { /* ignore */ } }, [fontSize]);
    useEffect(() => { try { localStorage.setItem('tnh_story_font_family', fontFamily); } catch { /* ignore */ } }, [fontFamily]);
    useEffect(() => { try { localStorage.setItem('tnh_story_art_collapsed', String(artCollapsed)); } catch { /* ignore */ } }, [artCollapsed]);

    const handleResetLayout = useCallback(() => {
        setSidebarWidth(260);
        setInspectorWidth(360);
        setReadingWidth('standard');
        setFontSize('md');
        setFontFamily('serif');
        setArtCollapsed(false);
        setFocusMode(false);
    }, []);

    const handleStartSidebarResize = useCallback((e) => {
        e.preventDefault();
        const startX = e.clientX;
        const startWidth = sidebarWidth;
        const onMove = (moveEvent) => {
            const delta = moveEvent.clientX - startX;
            setSidebarWidth(Math.max(220, Math.min(420, startWidth + delta)));
        };
        const onUp = () => {
            window.removeEventListener('mousemove', onMove);
            window.removeEventListener('mouseup', onUp);
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
    }, [sidebarWidth]);

    const handleToggleFocusMode = useCallback(() => {
        setFocusMode((prev) => {
            const next = !prev;
            if (next) {
                setStoriesCollapsedRaw(true);
                setIsPanelOpenRaw(false);
            } else {
                setStoriesCollapsedRaw(false);
            }
            return next;
        });
    }, []);

    // Auto-balance left Stories rail vs right Story Inspector below 1700px.
    const setIsPanelOpen = useCallback((updater) => {
        setIsPanelOpenRaw((prev) => {
            const next = typeof updater === 'function' ? updater(prev) : updater;
            if (next === true && typeof window !== 'undefined' && window.innerWidth < 1700) {
                setStoriesCollapsedRaw(true);
            }
            return next;
        });
    }, []);

    const setStoriesCollapsed = useCallback((updater) => {
        setStoriesCollapsedRaw((prev) => {
            const next = typeof updater === 'function' ? updater(prev) : updater;
            if (next === false && typeof window !== 'undefined' && window.innerWidth < 1700) {
                setIsPanelOpenRaw(false);
            }
            return next;
        });
    }, []);

    const openStoryInspectorTab = useCallback((tabId = 'state') => {
        setStoryInspectorTab(tabId);
        setIsPanelOpen(true);
    }, [setIsPanelOpen]);
    const [editorContent, setEditorContent] = useState('');
    const [beatInput, setBeatInput] = useState('');
    const [beatRole, setBeatRole] = useState('user');
    const [showCreateModal, setShowCreateModal] = useState(false);
    const [showParseModal, setShowParseModal] = useState(false);
    const pendingImportTextRef = useRef('');
    const [newStoryTitle, setNewStoryTitle] = useState('');
    const [newStoryWorldId, setNewStoryWorldId] = useState('');
    const textareaRef = useRef(null);
    const editorHandleRef = useRef(null);
    const isDirtyRef = useRef(false);
    const loadedChapterIdRef = useRef(null);

    const queryClient = useQueryClient();
    const { storyId: urlStoryId, chapterId: urlChapterId } = useParams();
    const navigate = useNavigate();
    const location = useLocation();
    // Worlds page "New Story" lands here with {newStory: true, worldId}:
    // open the create modal preseeded to that world.
    useEffect(() => {
        if (location.state?.newStory) {
            setNewStoryWorldId(location.state.worldId || '');
            setShowCreateModal(true);
            navigate(location.pathname, { replace: true, state: null });
        }
    }, [location.state, location.pathname, navigate]);
    const activeStoryId = urlStoryId || null;
    const activeChapterId = urlChapterId || null;

    const { data: stories = [], isLoading: storiesLoading, isError: isStoriesError, error: storiesError, refetch: refetchStories } = useStories();
    // `isError`/`error`/`refetch` below are load-bearing, and this is the story
    // surface's copy of the defect fixed in `useChatWorkspaceData.js`: each of
    // these six queries destructured `data` with a `= []` default and no
    // `isError`, and `StoryContextPanel` builds "No lorebooks" / "No
    // locations" straight off those arrays. A 503 therefore told the author of
    // a story built on four lorebooks that they had none. `queryErrors` is
    // passed down instead of an `isErrored` boolean because the panel gates
    // five different arrays and each needs its own noun.
    const { data: worlds = [], isError: isWorldsError, error: worldsError, refetch: refetchWorlds } = useWorlds();
    const { data: personas = [], isError: isPersonasError, error: personasError, refetch: refetchPersonas } = usePersonas();
    const { data: activeStory } = useStory(activeStoryId);
    const { data: chapters = [], isLoading: chaptersLoading, isError: isChaptersError, error: chaptersError, refetch: refetchChapters } = useStoryChapters(activeStoryId);
    const { data: lorebooks = [], isError: isLorebooksError, error: lorebooksError, refetch: refetchLorebooks } = useLorebooks();
    const { data: characters = [], isError: isCharactersError, error: charactersError, refetch: refetchCharacters } = useCharacters();
    const {
        data: locations = [], isError: isLocationsError, error: locationsError, refetch: refetchLocations,
    } = useLocations();
    // For the story context panel's Scenario row: Apply writes
    // `Story.scenario_id`, and the panel needs the name to show what was applied.
    const {
        data: scenarios = [], isError: isScenariosError, error: scenariosError, refetch: refetchScenarios,
    } = useScenarios();
    const { data: storyImages = [], isError: isStoryImagesError, error: storyImagesError, refetch: refetchStoryImages } = useStoryImages(activeStoryId);
    const { data: collectionsMap = {}, isError: isCollectionsError, error: collectionsError, refetch: refetchCollections } = useCollections('story');
    // Memoised: this page re-renders on every streamed token.
    const collectionsList = useMemo(
        () => Object.values(collectionsMap).sort((a, b) => (a.name || '').localeCompare(b.name || '')),
        [collectionsMap]
    );

    // One entry per FAILED context query. Built here, at the same choke point
    // as the destructuring above, and handed to `StoryContextPanel` whole — the
    // panel receives arrays and cannot reach a query object itself, which is why
    // `rg "isError|QueryErrorState|QueryGate"` over it returned nothing. Same
    // shape as the chat surface's `useChatWorkspaceData` `queryErrors`.
    const queryErrors = useMemo(() => {
        const map = {};
        const failures = [
            ['worlds', 'worlds', isWorldsError, worldsError, refetchWorlds],
            ['lorebooks', 'lorebooks', isLorebooksError, lorebooksError, refetchLorebooks],
            ['characters', 'characters', isCharactersError, charactersError, refetchCharacters],
            ['locations', 'locations', isLocationsError, locationsError, refetchLocations],
            ['scenarios', 'scenarios', isScenariosError, scenariosError, refetchScenarios],
            // The persona and collection pickers had the same `= []`/`= {}`
            // default and no `isError`, so a 503 showed them as "none assigned"
            // beside work that had them (the chat surface already gates both).
            ['personas', 'personas', isPersonasError, personasError, refetchPersonas],
            ['collections', 'collections', isCollectionsError, collectionsError, refetchCollections],
            // The three that build a LIST an empty state is written against.
            // `stories`, `chapters` and the story's images had the same `= []`
            // default and no `isError`, so a 503 rendered "No stories yet" /
            // "No chapters yet" / "No scenes generated yet" — each beside a
            // working Create button.
            ['stories', 'stories', isStoriesError, storiesError, refetchStories],
            ['chapters', 'chapters', isChaptersError, chaptersError, refetchChapters],
            ['storyImages', 'images', isStoryImagesError, storyImagesError, refetchStoryImages],
        ];
        for (const [key, noun, isError, error, refetch] of failures) {
            if (isError) map[key] = { error, refetch, noun };
        }
        return map;
    }, [
        isWorldsError, worldsError, refetchWorlds,
        isLorebooksError, lorebooksError, refetchLorebooks,
        isCharactersError, charactersError, refetchCharacters,
        isLocationsError, locationsError, refetchLocations,
        isScenariosError, scenariosError, refetchScenarios,
        isPersonasError, personasError, refetchPersonas,
        isCollectionsError, collectionsError, refetchCollections,
        isStoriesError, storiesError, refetchStories,
        isChaptersError, chaptersError, refetchChapters,
        isStoryImagesError, storyImagesError, refetchStoryImages,
    ]);

    const createStory = useCreateStory();
    const createChapter = useCreateChapter();
    const continueChapter = useContinueChapter();
    const branchChapter = useBranchChapter();
    const addStoryBeat = useAddStoryBeat();
    const deleteStory = useDeleteStory();
    const deleteChapter = useDeleteChapter();
    const updateChapter = useUpdateChapter();
    const reorderChapters = useReorderChapters();
    const illustrateChapter = useIllustrateChapter();
    const storyAiAction = useStoryAiAction();
    const retryLastContinuation = useRetryLastContinuation();
    const restoreRevision = useRestoreChapterRevision();
    const createRevision = useCreateChapterRevision();
    const [revisionsOpen, setRevisionsOpen] = useState(false);
    const chapterRevisions = useChapterRevisions(
        activeStoryId || null,
        revisionsOpen ? activeChapterId : null
    );
    const updateStoryBeat = useUpdateStoryBeat();
    const selectAlternate = useSelectStoryBeatAlternate();
    const deleteStoryBeat = useDeleteStoryBeat();
    const parseStory = useParseStory();
    const publishStory = usePublishStory();
    const narrateChapter = useNarrateChapter();
    const startChat = useStartChatFromStory();
    const discoverWorldbuilding = useDiscoverWorldbuilding();

    const [isExportModalOpen, setIsExportModalOpen] = useState(false);

    const wordCount = useMemo(() => {
        const text = editorContent || '';
        const trimmed = text.trim();
        if (!trimmed) return 0;
        return trimmed.split(/\s+/).length;
      
    }, [editorContent]);

    const readingTimeMinutes = useMemo(() => {
        return Math.max(1, Math.ceil(wordCount / 200));
     
    }, [wordCount]);

    const {
        isStreaming,
        setIsStreaming,
        isIllustrating,
        setIsIllustrating,
        streamingBaseRef,
        isStreamingRef
    } = useStoryStreaming({
        activeStoryId,
        activeChapterId,
        setEditorContent,
        isDirtyRef
    });

    const [illustratePrompt, setIllustratePrompt] = useState('');
    const [lastIllustrationPrompt, setLastIllustrationPrompt] = useState('');
    const [showIllustrateModal, setShowIllustrateModal] = useState(false);
    const [storyAction, setStoryAction] = useState(null);
    const [actionResult, setActionResult] = useState(null);
    const [isActionRunning, setIsActionRunning] = useState(false);
    const [aiDirective, setAiDirective] = useState('');
    const [showGallery, setShowGallery] = useState(false);
    const [editingCharacter, setEditingCharacter] = useState(null);
    const [editingLorebook, setEditingLorebook] = useState(null);
    const [showLorebookModal, setShowLorebookModal] = useState(false);
    const [editingLocation, setEditingLocation] = useState(null);
    const [showLocationModal, setShowLocationModal] = useState(false);
    const [discoveryDrawerOpen, setDiscoveryDrawerOpen] = useState(false);
    const [discoveredEntities, setDiscoveredEntities] = useState([]);

    const updateCharacter = useUpdateCharacter();

    const handleSaveCharacter = async (form) => {
        const { _avatarFile, ...payload } = form;
        if (editingCharacter) {
            await updateCharacter.mutateAsync({ id: editingCharacter.id, ...payload });
            setEditingCharacter(null);
        }
    };

    const [isSourceMode, setIsSourceMode] = useState(false);
    const [showBeatsPanel, setShowBeatsPanel] = useState(false);
    const [branchingBeatId, setBranchingBeatId] = useState(null);
    const [mobileTab, setMobileTab] = useState('write'); // 'stories' | 'chapters' | 'write' | 'context'
    const [isGeneratingTitle, setIsGeneratingTitle] = useState(false);
    // True once the user manually edits the editor — suppresses server-pushed
    // content updates (post-refetch sync) so typing is never clobbered.
    // Cancels the 30x1s title-generation poll when navigating away.
    const titlePollCancelledRef = useRef(false);

    useEffect(() => {
        titlePollCancelledRef.current = true;
        setSaveStatus('saved');
        return () => {
            titlePollCancelledRef.current = true;
        };
    }, [activeChapterId]);


    const { data: llmModels = [] } = useLLMAvailableModels();
    const { data: defaultLlmConfig } = useLLMDefaultProvider();
    const updateStory = useUpdateStory();
    const updateStoryMutate = updateStory.mutate;

        const runLLMJob = useLLMJobResult();
    const { confirm } = useConfirmation();

    const activeChapter = chapters?.find(ch => ch.id === activeChapterId);

    // Auto-select first story
    useEffect(() => {
        if (stories?.length > 0 && !activeStoryId) {
            navigate(`/story/${stories[0].id}`, { replace: true });
        }
     
    }, [stories, activeStoryId, navigate]);

    // Auto-select first chapter
    useEffect(() => {
        if (chapters?.length > 0 && activeStoryId && !activeChapterId) {
            // Wait for next tick to avoid synchronous cascading renders
            const timer = setTimeout(() => navigate(`/story/${activeStoryId}/chapter/${chapters[0].id}`, { replace: true }), 0);
            return () => clearTimeout(timer);
        }
     
    }, [chapters, activeStoryId, activeChapterId, navigate]);

    // Load chapter content into editor, and keep a clean editor in sync with the
    // server.
    useEffect(() => {
        // Guard: don't overwrite editor content while actively streaming
        if (isStreamingRef.current) return;

        const serverContent = activeChapter?.content || '';
        const chapterChanged = loadedChapterIdRef.current !== activeChapterId;

        if (chapterChanged) {
            // Flush the outgoing chapter's pending save BEFORE the buffer is
            // reused for the new one.
            //
            // The auto-save below is a 2s debounce, and its cleanup only
            // clears the timer. So switching chapters inside that window used to
            // destroy the pending write outright: the timer was cancelled, the
            // editor was then overwritten with the new chapter's content, and
            // `isDirtyRef` was reset — the user's last edits to the old chapter
            // were gone, with no error, no toast, and no way to recover. The
            // pending payload lives in a ref specifically so it outlives the
            // timer that would have written it.
            flushPendingSave();
            loadedChapterIdRef.current = activeChapterId;
            isDirtyRef.current = false;
        } else if (isDirtyRef.current) {
            // The user has unsaved work in the buffer. Never clobber it.
            return;
        }

        // Reordering or deleting a beat rewrites the chapter prose server-side.
        // Adopt it, otherwise the editor keeps showing text the server no longer
        // has — the mirror image of the auto-save bug above.
        // Wait for next tick to avoid synchronous cascading renders
        const timer = setTimeout(() => {
            setEditorContent(serverContent);
            streamingBaseRef.current = serverContent;
        }, 0);
        return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [activeChapterId, activeChapter]);

    const resolveMentionsTimerRef = useRef(null);

    useEffect(() => {
        if (!activeStoryId || !editorContent || !activeStory) return;

        if (resolveMentionsTimerRef.current) clearTimeout(resolveMentionsTimerRef.current);

        resolveMentionsTimerRef.current = setTimeout(() => {
            const regex = /\[([^\]]+)\]\(\/world-vault\?(character|lorebook|location)=([a-f0-9-]+)\)/g;
            const mentions = [];
            let match;
            while ((match = regex.exec(editorContent)) !== null) {
                mentions.push({ type: match[2], id: match[3] });
            }

            const currentCharIds = activeStory.character_ids || [];
            const currentLoreIds = activeStory.lorebook_ids || [];
            const currentLocIds = activeStory.location_ids || [];

            const newCharIds = [...new Set([...currentCharIds, ...mentions.filter(m => m.type === 'character').map(m => m.id)])];
            const newLoreIds = [...new Set([...currentLoreIds, ...mentions.filter(m => m.type === 'lorebook').map(m => m.id)])];
            const newLocIds = [...new Set([...currentLocIds, ...mentions.filter(m => m.type === 'location').map(m => m.id)])];

            const hasChanges =
                newCharIds.length !== currentCharIds.length ||
                newLoreIds.length !== currentLoreIds.length ||
                newLocIds.length !== currentLocIds.length;

            if (hasChanges) {
                updateStoryMutate({
                    id: activeStoryId,
                    character_ids: newCharIds,
                    lorebook_ids: newLoreIds,
                    location_ids: newLocIds,
                });
            }
        }, 800);

        return () => {
            if (resolveMentionsTimerRef.current) clearTimeout(resolveMentionsTimerRef.current);
        };
    }, [editorContent, activeStoryId, activeStory, updateStoryMutate]);

    const handleParseStoryComplete = async (text) => {
        setShowParseModal(false);
        // Story creation is gated on world + cast + location + scenario, and
        // the parsed text's cast doesn't exist yet — so the import now lands
        // in the same create modal (title preseeded), and the chapter+parse
        // steps run from its confirmation. No bare, ingredient-less stories.
        const titleMatch = text.trim().split('\n')[0].substring(0, 50).replace(/[^\w\s-]/gi, '').trim();
        pendingImportTextRef.current = text;
        setNewStoryTitle(titleMatch || 'Imported Story');
        setShowCreateModal(true);
    };



    // Auto-resize textarea — debounced to avoid layout thrashing on mobile
    useEffect(() => {
        const timer = setTimeout(() => {
            if (textareaRef.current) {
                textareaRef.current.style.height = 'auto';
                textareaRef.current.style.height = `${textareaRef.current.scrollHeight}px`;
            }
        }, 150);
        return () => clearTimeout(timer);
     
    }, [editorContent]);

    // Auto-save chapter content — debounced (2s after last keystroke) so we
    // don't hammer the API. Skipped while streaming (the server pushes the
    // updated content via WebSocket and refetches).
    const autoSaveTimerRef = useRef(null);
    // The chapter content waiting to be written, held separately from the timer
    // that would have written it.
    //
    // Holding it here is what makes the debounce safe to cancel. A debounce is
    // *designed* to drop its work when it is reset, which is right for a search
    // box and catastrophic for an editor: every way this timer could be cleared
    // (chapter switch, story switch, unmount, the Ctrl+S guard) took the user's
    // uncommitted text with it. The ref survives all of them, and
    // `flushPendingSave` writes it on the way out.
    const pendingSaveRef = useRef(null);
    const updateChapterMutateAsync = updateChapter.mutateAsync;

    const flushPendingSave = useCallback(async () => {
        const pending = pendingSaveRef.current;
        if (!pending) return;
        pendingSaveRef.current = null;
        if (autoSaveTimerRef.current) {
            clearTimeout(autoSaveTimerRef.current);
            autoSaveTimerRef.current = null;
        }
        setSaveStatus('saving');
        try {
            await updateChapterMutateAsync(pending);
            isDirtyRef.current = false;
            setSaveStatus('saved');
        } catch {
            // Put it back so a later flush — or the beforeunload guard — can
            // still try, and tell the user it did not stick.
            pendingSaveRef.current = pending;
            setSaveStatus('dirty');
            toast.error('Chapter auto-save failed');
        }
    }, [updateChapterMutateAsync]);

    // Unmount, and a browser tab close / reload. React cleanups do not reliably
    // run for a tab being closed, and a story sandbox is exactly where someone
    // has an afternoon of prose they will notice losing. The prompt is
    // suppressed in the common case because by the time this runs the debounce
    // has usually already fired and the ref is empty.
    useEffect(() => {
        const onBeforeUnload = (event) => {
            if (!pendingSaveRef.current) return;
            event.preventDefault();
            // Chrome requires returnValue to be set to trigger the dialog.
            event.returnValue = '';
        };
        window.addEventListener('beforeunload', onBeforeUnload);
        return () => {
            window.removeEventListener('beforeunload', onBeforeUnload);
            flushPendingSave();
        };
    }, [flushPendingSave]);

    useEffect(() => {
        if (!activeChapterId || isStreaming) return;
        // Only a *user* edit may be auto-saved. A buffer that differs from the
        // server is not necessarily stale local state: reordering or deleting a
        // beat rewrites the chapter prose server-side, and this effect used to
        // PUT the pre-reorder buffer back over that rewrite — silently reverting
        // the surgery, with no user action and no error. `isDirtyRef` is set
        // only by `onEditorChange`, so it distinguishes the two cases exactly.
        if (!isDirtyRef.current) return;
        if (activeChapterId !== loadedChapterIdRef.current) return;

        // The payload is recorded *before* the timer is armed, so it exists even
        // if this effect is cleaned up in the same tick it ran.
        pendingSaveRef.current = {
            storyId: activeStoryId,
            chapterId: activeChapterId,
            content: editorContent,
        };

        autoSaveTimerRef.current = setTimeout(() => {
            // The timer only proposes. `flushPendingSave` re-checks that the
            // payload still belongs to the chapter the editor is showing, so a
            // timer that fires after a switch writes nothing rather than
            // writing the old chapter's text over the new one.
            if (
                pendingSaveRef.current?.chapterId !== loadedChapterIdRef.current
                || isStreamingRef.current
            ) {
                return;
            }
            flushPendingSave();
        }, 1500);

        // Cancel the timer only. The payload stays in `pendingSaveRef` and is
        // written by `flushPendingSave` on the way out — from the chapter-change
        // branch above, or from unmount. Clearing the payload here as well is
        // what lost the text.
        return () => clearTimeout(autoSaveTimerRef.current);
    // Depend on the stable mutateAsync reference, not the mutation result
    // object: react-query v5 returns a new object literal from useMutation on
    // every render, so including it cleared the timer and restarted the 2s
    // window on every background re-render (queue poll, WS isIllustrating,
    // revisions refetch) and the save could never fire.
    //
    // `activeChapter?.content` is deliberately NOT a dependency. This effect
    // must react to local edits only; re-running it because the server changed
    // the chapter is what turned every server-side prose rewrite into a
    // destructive write-back.
    }, [editorContent, activeChapterId, isStreaming, activeStoryId, flushPendingSave, isStreamingRef]);

    const handleContinue = useCallback(async () => {
        if (!activeStoryId || !activeChapterId || isStreaming) return;
        setIsStreaming(true);
        streamingBaseRef.current = editorContent;
        try {
            const dir = aiDirective.trim();
            await continueChapter.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId,
                prompt: '',
                ...(dir ? { directive: dir } : {}),
            });
            setAiDirective('');
            toast('AI is continuing the story...', { icon: '📖' });
        } catch {
            toast.error('Failed to start story continuation');
            setIsStreaming(false);
        }
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [activeStoryId, activeChapterId, isStreaming, continueChapter, editorContent, aiDirective]);

    const handleDirectorChoice = useCallback(async (choiceText) => {
        if (!activeStoryId || !activeChapterId || isStreaming) return;
        setIsStreaming(true);
        streamingBaseRef.current = editorContent;
        try {
            await continueChapter.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId,
                prompt: '',
                directive: choiceText,
            });
            toast(`Directing: "${choiceText}"`, { icon: '🎬' });
        } catch {
            toast.error('Failed to execute story action');
            setIsStreaming(false);
        }
    }, [activeStoryId, activeChapterId, isStreaming, continueChapter, editorContent, setIsStreaming, streamingBaseRef]);

    const handleScanWorldbuilding = useCallback(async () => {
        if (!activeStoryId || !activeChapterId || discoverWorldbuilding.isPending) return;
        try {
            toast('Scanning scene for worldbuilding lore...', { icon: '🔍' });
            const result = await discoverWorldbuilding.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId,
            });
            setDiscoveredEntities(result?.discoveries || []);
            setDiscoveryDrawerOpen(true);
        } catch {
            toast.error('Failed to discover worldbuilding elements');
        }
    }, [activeStoryId, activeChapterId, discoverWorldbuilding]);

    const captureEditorSelection = useCallback(() => {
        const handleSel = editorHandleRef.current?.getSelection?.();
        if (handleSel) return handleSel;
        if (textareaRef.current) {
            const { selectionStart: s, selectionEnd: e, value } = textareaRef.current;
            if (s !== e) return { mode: 'source', start: s, end: e, text: value.substring(s, e) };
        }
        return null;
    }, []);

    const handleOpenStoryAction = useCallback((action) => {
        if (!activeStoryId || !activeChapterId || isStreaming || isActionRunning) return;
        const sel = captureEditorSelection();
        if (!sel && action !== 'summarize') {
            toast.error('Select some text in the editor first');
            return;
        }
        setStoryAction({
            action,
            mode: sel?.mode || 'source',
            start: sel?.start ?? editorContent.length,
            end: sel?.end ?? editorContent.length,
            selectionText: sel ? sel.text : editorContent,
            directive: '',
        });
        setActionResult(null);
     
    }, [activeStoryId, activeChapterId, isStreaming, isActionRunning, captureEditorSelection, editorContent]);

    const handleConfirmStoryAction = useCallback(async () => {
        if (!storyAction || isActionRunning || !activeStoryId || !activeChapterId) return;
        setIsActionRunning(true);
        try {
            const { job_id } = await storyAiAction.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId,
                action: storyAction.action,
                target_text: storyAction.selectionText,
                directive: storyAction.directive,
            });
            const { text } = await awaitJobText({ jobId: job_id, queryClient });
            if (!text) {
                toast.error('AI returned no text');
                return;
            }
            setActionResult(text.trim());
        } catch {
            toast.error('AI action failed');
        } finally {
            setIsActionRunning(false);
        }
     
    }, [storyAction, isActionRunning, activeStoryId, activeChapterId, storyAiAction, queryClient]);

    const handleCloseStoryAction = useCallback(() => {
        if (isActionRunning) return;
        setStoryAction(null);
        setActionResult(null);
    }, [isActionRunning]);

    const handleApplyStoryAction = useCallback((insertAtCursor = false) => {
        if (!storyAction || !actionResult) return;
        const { action, mode, start, end } = storyAction;
        let next;
        if (editorHandleRef.current?.replaceSelection) {
            const useInsert = insertAtCursor || (action !== 'rewrite' && action !== 'expand');
            next = editorHandleRef.current.replaceSelection(actionResult, {
                mode,
                start,
                end,
                insertAtCursor: useInsert,
            });
        } else if ((action === 'rewrite' || action === 'expand') && !insertAtCursor) {
            next = editorContent.slice(0, start) + actionResult + editorContent.slice(end);
        } else {
            const pos = Math.min(start, editorContent.length);
            const sepBefore = pos > 0 && !/\n\n$/.test(editorContent.slice(0, pos)) ? '\n\n' : '';
            next = editorContent.slice(0, pos) + sepBefore + actionResult + '\n\n' + editorContent.slice(pos);
        }
        next = next.replace(/\n{4,}/g, '\n\n\n');
        isDirtyRef.current = true;
        setSaveStatus('dirty');
        setEditorContent(next);
        streamingBaseRef.current = next;
        setStoryAction(null);
        setActionResult(null);
        toast.success('Applied to chapter');
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [storyAction, actionResult, editorContent]);

    const handleRetryLast = useCallback(async () => {
        if (!activeStoryId || !activeChapterId || isStreaming || retryLastContinuation.isPending) return;
        const ok = await confirm({
            title: 'Retry Last Continuation',
            message: "Discard the AI's most recent continuation and generate a fresh one?",
            confirmText: 'Retry',
        });
        if (!ok) return;
        try {
            await retryLastContinuation.mutateAsync({ storyId: activeStoryId, chapterId: activeChapterId });
            const key = buildQueryKey(QUERY_KEYS.STORIES, activeStoryId, 'chapters');
            await queryClient.invalidateQueries({ queryKey: key });
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES, activeStoryId, 'timeline') });
            const data = queryClient.getQueryData(key);
            const fresh = Array.isArray(data) ? data.find(ch => ch.id === activeChapterId) : null;
            const trimmed = fresh?.content ?? '';
            isDirtyRef.current = false;
            setEditorContent(trimmed);
            streamingBaseRef.current = trimmed;
            setIsStreaming(true);
            toast('Retrying continuation...', { icon: '🔁' });
        } catch {
            toast.error('Failed to retry last continuation');
        }
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [activeStoryId, activeChapterId, isStreaming, retryLastContinuation, confirm, queryClient]);

    const handleSaveRevision = useCallback(async () => {
        if (!activeStoryId || !activeChapterId || createRevision.isPending) return;
        try {
            await createRevision.mutateAsync({ storyId: activeStoryId, chapterId: activeChapterId });
            toast.success('Snapshot saved');
        } catch {
            toast.error('Failed to save snapshot');
        }
    }, [activeStoryId, activeChapterId, createRevision]);

    const handleRestoreRevision = useCallback(async (rev) => {
        if (!activeStoryId || !activeChapterId || restoreRevision.isPending) return;
        const ok = await confirm({
            title: 'Restore Revision',
            message: 'Replace the current chapter prose with this snapshot? The current text is snapshotted first, so this can be undone.',
            confirmText: 'Restore',
        });
        if (!ok) return;
        try {
            await restoreRevision.mutateAsync({ storyId: activeStoryId, chapterId: activeChapterId, revisionId: rev.id });
            const key = buildQueryKey(QUERY_KEYS.STORIES, activeStoryId, 'chapters');
            await queryClient.invalidateQueries({ queryKey: key });
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.STORIES, activeStoryId, 'timeline') });
            const data = queryClient.getQueryData(key);
            const fresh = Array.isArray(data) ? data.find(ch => ch.id === activeChapterId) : null;
            const restored = fresh?.content ?? '';
            isDirtyRef.current = false;
            setEditorContent(restored);
            streamingBaseRef.current = restored;
            setRevisionsOpen(false);
            toast.success('Revision restored');
        } catch {
            toast.error('Failed to restore revision');
        }
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [activeStoryId, activeChapterId, restoreRevision, confirm, queryClient]);

    const handleAutoGenerateTitle = async () => {
        if (!activeStoryId || !activeChapterId) return;
        titlePollCancelledRef.current = false;
        setIsGeneratingTitle(true);
        toast('Generating title...', { icon: '🤖' });
        try {
            const { text, cancelled } = await runLLMJob({
                workflow: {
                    model: defaultLlmConfig?.model_id || null,
                    messages: [
                        { role: "system", content: "You are an expert author. Analyze the following story chapter and generate a short, catchy title (max 5 words). Output ONLY the title, no quotes or prefix." },
                        { role: "user", content: editorContent.substring(0, 2000) || "A new beginning." }
                    ]
                },
                isCancelled: () => titlePollCancelledRef.current,
            });
            if (cancelled) return;
            if (!text) {
                toast.error('Title generation failed');
                return;
            }
            const newTitle = text.replace(/["']/g, '');
            await updateChapter.mutateAsync({ storyId: activeStoryId, chapterId: activeChapterId, title: newTitle });
            toast.success('Title generated!');
        } catch {
            toast.error('Failed to generate title');
        } finally {
            setIsGeneratingTitle(false);
        }
    };

    const handleAddBeat = useCallback(async () => {
        if (!beatInput.trim() || !activeStoryId || !activeChapterId) return;
        try {
            const newBeat = beatInput.trim();
            const snippet = beatRole === 'user' ? `\n\n> ${newBeat}\n\n` : `\n\n${newBeat}\n\n`;
            const newContent = editorContent ? editorContent.replace(/\n+$/, '') + snippet : snippet;
            setEditorContent(newContent);
            streamingBaseRef.current = newContent;

            await addStoryBeat.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId,
                content: newBeat,
                role: beatRole,
            });
            setBeatInput('');
            invalidateStoryChaptersAndTimeline(queryClient, activeStoryId);
            toast.success('Beat added');
        } catch {
            toast.error('Failed to add beat');
        }
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [beatInput, beatRole, activeStoryId, activeChapterId, addStoryBeat, queryClient, editorContent]);

    const handleBranchFromBeat = useCallback(async (beatId) => {
        if (!activeStoryId || !activeChapterId || isStreaming || branchChapter.isPending) return;
        const ok = await confirm({
            title: 'Branch Story',
            message: 'Fork the story from this beat into a new chapter? The original chapter is untouched.',
            confirmText: 'Branch',
        });
        if (!ok) return;
        setBranchingBeatId(beatId);
        try {
            const branch = await branchChapter.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId,
                fromBeatId: beatId,
            });
            invalidateStoryChaptersAndTimeline(queryClient, activeStoryId);
            navigate(`/story/${activeStoryId}/chapter/${branch.id}`);
            toast.success('Branch created');
        } catch {
            toast.error('Failed to create branch');
        } finally {
            setBranchingBeatId(null);
        }
     
    }, [activeStoryId, activeChapterId, isStreaming, branchChapter, confirm, queryClient, navigate]);

    const handleReorderBeats = useCallback(async (newBeats) => {
        if (!activeStoryId || !activeChapterId || isStreaming) return;
        try {
            await updateChapter.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId,
                beats: newBeats,
            });
            invalidateStoryChaptersAndTimeline(queryClient, activeStoryId);
            toast.success('Beats reordered');
        } catch {
            toast.error('Failed to reorder beats');
        }
    }, [activeStoryId, activeChapterId, isStreaming, updateChapter, queryClient]);

    // Mirror the backend's beat-prose surgery locally so the open editor
    // stays in sync with the persisted chapter after a beat edit/delete.
    const syncEditorWithBeat = useCallback((oldContent, oldRole, newContent, newRole) => {
        setEditorContent((prev) => {
            if (!prev) return prev;
            const fmt = (c, r) => (r === 'user' ? `\n\n> ${c}\n\n` : `\n\n${c}\n\n`);
            let next = prev;
            let replaced = false;
            if (newContent != null) {
                const oldSnip = fmt(oldContent, oldRole);
                const i = next.lastIndexOf(oldSnip);
                if (i >= 0) {
                    next = next.slice(0, i) + fmt(newContent, newRole) + next.slice(i + oldSnip.length);
                    replaced = true;
                }
            } else {
                const snip = fmt(oldContent, oldRole);
                const i = next.lastIndexOf(snip);
                if (i >= 0) {
                    next = (next.slice(0, i) + '\n\n' + next.slice(i + snip.length)).trim();
                    replaced = true;
                }
            }
            if (replaced) {
                streamingBaseRef.current = next.replace(/\n{4,}/g, '\n\n\n');
                return streamingBaseRef.current;
            }
            return prev;
        });
    }, [streamingBaseRef]);

    const handleSelectAlternate = useCallback(async (beatId, index) => {
        if (!activeStoryId || !activeChapterId || isStreaming) return;
        try {
            // Switching is optimistic in the hook: the response replaces the
            // chapter wholesale, so the prose on screen has to move with it.
            await selectAlternate.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId,
                beatId,
                index,
            });
        } catch {
            toast.error('Could not switch to that take');
        }
    }, [activeStoryId, activeChapterId, isStreaming, selectAlternate]);

    const handleEditBeat = useCallback(async (beatId, patch) => {
        if (!activeStoryId || !activeChapterId || isStreaming) return;
        const beat = (activeChapter?.beats || []).find((b) => b?.id === beatId);
        if (!beat) return;
        try {
            await updateStoryBeat.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId,
                beatId,
                content: patch.content,
                role: patch.role,
            });
            const oldContent = beat.content || '';
            const oldRole = beat.role || 'narrator';
            const newContent = patch.content !== undefined ? patch.content : oldContent;
            const newRole = patch.role !== undefined ? patch.role : oldRole;
            if (newContent !== oldContent || newRole !== oldRole) {
                syncEditorWithBeat(oldContent, oldRole, newContent, newRole);
            }
            invalidateStoryChaptersAndTimeline(queryClient, activeStoryId);
            toast.success('Beat updated');
        } catch (err) {
            toast.error(err?.message || 'Failed to update beat');
        }
    }, [activeStoryId, activeChapterId, activeChapter, isStreaming, updateStoryBeat, syncEditorWithBeat, queryClient]);

    const handleDeleteBeat = useCallback(async (beatId) => {
        if (!activeStoryId || !activeChapterId || isStreaming) return;
        const beat = (activeChapter?.beats || []).find((b) => b?.id === beatId);
        if (!beat) return;
        const ok = await confirm({
            title: 'Delete Beat',
            message: 'Remove this beat and its text from the chapter prose?',
            confirmText: 'Delete',
        });
        if (!ok) return;
        try {
            await deleteStoryBeat.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId,
                beatId,
            });
            syncEditorWithBeat(beat.content || '', beat.role || 'narrator', null, null);
            invalidateStoryChaptersAndTimeline(queryClient, activeStoryId);
            toast.success('Beat deleted');
        } catch (err) {
            toast.error(err?.message || 'Failed to delete beat');
        }
    }, [activeStoryId, activeChapterId, activeChapter, isStreaming, deleteStoryBeat, confirm, syncEditorWithBeat, queryClient]);

    const handleReorderChapters = useCallback(async (newChapters) => {
        if (!activeStoryId || reorderChapters.isPending) return;
        try {
            await reorderChapters.mutateAsync({
                storyId: activeStoryId,
                chapterIds: newChapters.map(c => c.id),
            });
            toast.success('Chapters reordered');
        } catch {
            toast.error('Failed to reorder chapters');
        }
    }, [activeStoryId, reorderChapters]);

    const handleCreateStory = async (data) => {
        return createStory.mutateAsync(data);
    };

    const _handleCreateStoryFromModal = async (config) => {
        // The modal (CreateStoryModal) owns the ingredient gate: world first,
        // then cast/location/scenario. This handler just persists its config;
        // the backend re-enforces the same rules.
        const title = (config?.title || newStoryTitle).trim();
        if (!title) return;
        try {
            const story = await handleCreateStory({
                title,
                world_id: config?.world_id || newStoryWorldId || undefined,
                character_ids: config?.character_ids || [],
                location_ids: config?.location_ids || [],
                scenario_id: config?.scenario_id || undefined,
                persona_id: config?.persona_id || undefined,
                start_day: config?.start_day ?? 1,
                start_tick: config?.start_tick ?? undefined,
                start_location_id: config?.start_location_id || undefined,
                start_location_label: config?.start_location_label || undefined,
                require_anchor: config?.require_anchor ?? true,
            });
            if (warnIfWorldIgnored(story, config?.world_id || newStoryWorldId, 'story')) toast(WORLD_IGNORED_MESSAGE('story'));
            setNewStoryTitle('');
            setNewStoryWorldId('');
            setShowCreateModal(false);
            if (pendingImportTextRef.current) {
                const text = pendingImportTextRef.current;
                pendingImportTextRef.current = '';
                const created = await createChapter.mutateAsync({
                    storyId: story.id,
                    data: { title: 'Chapter 1', content: text },
                });
                await parseStory.mutateAsync({ storyId: story.id, text });
                const target = created?.id ? `/story/${story.id}/chapter/${created.id}` : `/story/${story.id}`;
                navigate(target, { replace: true });
                toast.success('Story imported. AI is parsing Characters & Lore in the background!');
            }
        } catch (err) {
            toast.error(err?.message || 'Failed to create story');
        }
    };

    const handleCreateChapter = async (data) => {
        return createChapter.mutateAsync({ storyId: activeStoryId, data });
    };

    const handleDeleteStory = async (story) => {
        const ok = await confirm({
            title: 'Delete Story',
            message: `Are you sure you want to delete "${story.title}"? All chapters will be lost.`,
            confirmText: 'Delete',
            isDangerous: true,
        });
        if (!ok) return;
        try {
            await deleteStory.mutateAsync(story.id);
            if (activeStoryId === story.id) {
                const remaining = stories.filter(s => s.id !== story.id);
                if (remaining.length > 0) {
                    navigate(`/story/${remaining[0].id}`);
                } else {
                    navigate('/story');
                }
            }
            toast.success('Story deleted');
        } catch {
            toast.error('Failed to delete story');
        }
    };

    const handleExportStory = useCallback(() => {
        if (!activeStoryId) return;
        setIsExportModalOpen(true);
     
    }, [activeStoryId]);

    const handlePublishStory = useCallback(() => {
        if (!activeStoryId) return;
        publishStory.mutate({ storyId: activeStoryId }, {
            onSuccess: async (data) => {
                // The publish and the copy are two facts with two answers.
                toast.success('Story published!');
                // `await`, not `.then()`: on a non-secure origin the
                // `navigator.clipboard` dereference throws SYNCHRONOUSLY, so
                // there is no promise for `.then`/`.catch` to attach to and the
                // "Shareable link copied" toast below was unreachable — while
                // the "Story published!" toast above it had already fired.
                // Measured: `http://100.150.0.4:5174` → `{"secure":false,
                // "clip":false}`.
                if (data?.read_url) {
                    const copied = await copyToClipboard(window.location.origin + data.read_url);
                    if (copied) {
                        toast('Shareable link copied to clipboard!', { icon: '🔗' });
                    } else {
                        toast.error('Story published, but the link could not be copied on this address.');
                    }
                }
            },
            onError: (e) => toast.error(`Publish failed: ${e.message}`),
        });
     
    }, [activeStoryId, publishStory]);

    const handleNarrateChapter = useCallback((chapterId) => {
        if (!activeStoryId) return;
        // Guard on the button, not just the server. Narration is a paid TTS job
        // with no visible indicator, so a double-click queued two identical
        // syntheses and both billed — and the second finished silently on top of
        // the first.
        if (narrateChapter.isPending) return;
        narrateChapter.mutate({ storyId: activeStoryId, chapterId }, {
            onSuccess: () => toast.success('Narration job queued'),
            onError: (e) => toast.error(`Narration failed: ${e.message}`),
        });
     
    }, [activeStoryId, narrateChapter]);

    const handleDeleteChapter = async (chapterId) => {
        if (!activeStoryId) return;
        const ok = await confirm({
            title: 'Delete Chapter',
            message: 'This permanently removes the chapter and its content. This cannot be undone.',
            confirmText: 'Delete',
            isDangerous: true,
        });
        if (!ok) return;
        try {
            await deleteChapter.mutateAsync({ storyId: activeStoryId, chapterId });
            if (activeChapterId === chapterId) {
                const remaining = chapters.filter(ch => ch.id !== chapterId);
                if (remaining.length > 0) {
                    navigate(`/story/${activeStoryId}/chapter/${remaining[0].id}`);
                } else {
                    navigate(`/story/${activeStoryId}`);
                }
            }
            toast.success('Chapter deleted');
        } catch {
            toast.error('Failed to delete chapter');
        }
    };

    const handleSaveChapter = useCallback(async () => {
        if (!activeStoryId || !activeChapterId || isStreaming) return;
        pendingSaveRef.current = null;
        if (autoSaveTimerRef.current) {
            clearTimeout(autoSaveTimerRef.current);
            autoSaveTimerRef.current = null;
        }
        setSaveStatus('saving');
        try {
            await updateChapter.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId,
                content: editorContent
            });
            isDirtyRef.current = false;
            setSaveStatus('saved');
            toast.success('Chapter saved');
        } catch {
            setSaveStatus('dirty');
            toast.error('Failed to save chapter');
        }
     
    }, [activeStoryId, activeChapterId, editorContent, isStreaming, updateChapter]);

    const [isUpgradingChronicle, setIsUpgradingChronicle] = useState(false);

    const handleUpgradeToChronicle = useCallback(async () => {
        if (!activeStoryId || isUpgradingChronicle) return;
        setIsUpgradingChronicle(true);
        const toastId = toast.loading('Upgrading Story into a Unified Chronicle…');
        try {
            const res = await chronicleApi.upgradeStoryToChronicle(activeStoryId);
            toast.success(
                `Upgraded ${res.chapter_count} chapter${res.chapter_count === 1 ? '' : 's'} into a Unified Chronicle!`,
                { id: toastId }
            );
            navigate(`/chat/${res.chat_id}`);
        } catch (err) {
            toast.error(err?.message || 'Failed to upgrade story', { id: toastId });
        } finally {
            setIsUpgradingChronicle(false);
        }
    }, [activeStoryId, isUpgradingChronicle, navigate]);

    const handleStartChat = useCallback(async () => {
        if (!activeStoryId) return;
        try {
            const res = await startChat.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId || undefined,
            });
            toast.success(`Roleplay Chat ready: "${res.name || 'Untitled chat'}"`);
            if (res.chat_id) {
                navigate(`/chat/${res.chat_id}`);
            }
        } catch (err) {
            toast.error(err?.message || 'Failed to start chat from story');
        }
    }, [activeStoryId, activeChapterId, startChat, navigate]);

    useEffect(() => {
        const onKeyDown = (e) => {
            const target = e.target;
            const typing =
                target instanceof HTMLElement &&
                (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable);

            // These two shortcuts are modifier-based and target the chapter the
            // user is writing, so unlike every other handler in the app they must
            // NOT bail when the caret is in a field. The guard was unconditional,
            // and the chapter editor IS a <textarea> — so `Ctrl+S` and
            // `Ctrl+Shift+C` were dead in the only place they are useful, while
            // the Keyboard Shortcuts modal (mounted globally from Layout) still
            // advertised them. `Ctrl+S` additionally fell through to the
            // browser's "Save page" dialog.
            //
            // Text inputs other than the chapter editor are still excluded, so a
            // search box or a rename field keeps its native behaviour.
            const isChapterEditor =
                target instanceof HTMLElement &&
                (target.tagName === 'TEXTAREA' || target.isContentEditable);

            if (typing && !isChapterEditor) return;

            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
                e.preventDefault();
                handleSaveChapter();
            } else if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                handleContinue();
            } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'f') {
                e.preventDefault();
                handleToggleFocusMode();
            } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'c') {
                e.preventDefault();
                if (editorContent) {
                    // `copyToClipboard`, not `navigator.clipboard.writeText(...).then().catch()`:
                    // a bare promise chain does NOT contain a synchronous
                    // TypeError thrown by the dereference itself. This handler
                    // runs from a keydown listener, so the throw also had
                    // nowhere to surface — Ctrl+Shift+C did nothing at all on a
                    // LAN address, with no message.
                    copyToClipboard(editorContent).then((copied) => {
                        if (copied) {
                            toast.success('Chapter content copied to clipboard');
                        } else {
                            toast.error('Failed to copy content');
                        }
                    }).catch(() => {
                        toast.error('Failed to copy content');
                    });
                }
            }
        };
        window.addEventListener('keydown', onKeyDown);
        return () => window.removeEventListener('keydown', onKeyDown);
    }, [handleSaveChapter, handleContinue, handleToggleFocusMode, editorContent]);

    const handleIllustrate = useCallback(async () => {
        if (!activeStoryId || !activeChapterId || isIllustrating) return;
        
        let selectedText = editorHandleRef.current?.getSelection?.()?.text || '';
        if (!selectedText && textareaRef.current) {
            const start = textareaRef.current.selectionStart;
            const end = textareaRef.current.selectionEnd;
            if (start !== end) {
                selectedText = textareaRef.current.value.substring(start, end);
            }
        }
        if (!selectedText) {
            selectedText = window.getSelection()?.toString() || '';
        }
        
        if (selectedText) {
            setIllustratePrompt(selectedText);
        } else {
            setIllustratePrompt(lastIllustrationPrompt);
        }
        
        setShowIllustrateModal(true);
     
    }, [activeStoryId, activeChapterId, isIllustrating, lastIllustrationPrompt]);

    const handleConfirmIllustrate = useCallback(async () => {
        if (!activeStoryId || !activeChapterId) return;
        setIsIllustrating(true);
        setShowIllustrateModal(false);
        try {
            await illustrateChapter.mutateAsync({
                storyId: activeStoryId,
                chapterId: activeChapterId,
                image_prompt: illustratePrompt.trim()
            });
            setLastIllustrationPrompt(illustratePrompt.trim());
            setIllustratePrompt('');
            toast('Generating illustration...', { icon: '🎨' });
        } catch {
            toast.error('Failed to start illustration');
            setIsIllustrating(false);
        }
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [activeStoryId, activeChapterId, illustratePrompt, illustrateChapter]);

    const handleBatchVariations = useCallback(() => {
        if (!lastIllustrationPrompt) return;
        // Blocked sessionStorage must not strand the button (2026-12-10
        // F-33): warn and still navigate — the batch page opens blank
        // instead of the click doing nothing.
        try {
            sessionStorage.setItem('tnhfantasy_batch_prompt', lastIllustrationPrompt);
        } catch {
            toast.error('Could not hand the prompt to Batch Generate (browser storage unavailable).');
        }
        navigate('/batch-generate');
    }, [lastIllustrationPrompt, navigate]);

    const handleStoryTitleUpdate = async (e) => {
        const newTitle = e.target.value;
        // The early return on `!newTitle.trim()` meant clearing the field and
        // blurring did nothing server-side, while the input kept displaying
        // empty — so the UI and the database silently diverged. The backend
        // accepts an empty title (there is no min-length on it), so the only
        // question is whether the story exists.
        if (!activeStoryId) return;
        if (newTitle === (activeStory?.title ?? '')) return;
        try {
            await updateStory.mutateAsync({ id: activeStoryId, title: newTitle.trim() });
        } catch {
            toast.error('Failed to save story title');
        }
    };

    const handleSaveImageToCollection = useCallback(async (collectionId, path) => {
        if (!collectionId || !path) return;
        try {
            await addImagesToCollection(collectionId, [path]);
            queryClient.invalidateQueries({ queryKey: ['collections'] });
            toast.success('Image saved to collection');
        } catch {
            toast.error('Failed to save image');
        }
     
    }, [queryClient]);

    const storyMood = useMemo(
        () => resolveWorldMood(worlds.find((w) => w.id === activeStory?.world_id) || null),
        [worlds, activeStory?.world_id]
    );

    return (
        <PlayShell mood={storyMood}>
            <div className="flex flex-1 min-h-0 relative z-10">
            <div
                className={clsx(
                    "lg:static inset-y-0 left-0 transform lg:transform-none transition-transform duration-300 ease-in-out h-full flex-col shrink-0 relative border-r border-white/5",
                    mobileTab === 'stories'
                        ? "absolute inset-0 w-full z-40 bg-[#0B0E14] flex"
                        : storiesCollapsed ? "hidden" : "hidden lg:flex"
                )}
                style={mobileTab === 'stories' ? undefined : { width: sidebarWidth }}
            >
                <StorySidebar
                    stories={stories}
                    onImportParse={() => setShowParseModal(true)}
                    activeStoryId={activeStoryId}
                    onSelectStory={(id) => { navigate(`/story/${id}`); setMobileTab('write'); }}
                    onCreateStory={handleCreateStory}
                    onDeleteStory={handleDeleteStory}
                    isLoading={storiesLoading}
                    isError={queryErrors.stories != null}
                    error={queryErrors.stories?.error}
                    onRetry={queryErrors.stories?.refetch}
                />
                {activeStoryId && (
                    <ChapterSidebar
                        chapters={chapters}
                        activeChapterId={activeChapterId}
                        onSelectChapter={(id) => { navigate(`/story/${activeStoryId}/chapter/${id}`); setMobileTab('write'); }}
                        onCreateChapter={handleCreateChapter}
                        onDeleteChapter={handleDeleteChapter}
                        onReorder={handleReorderChapters}
                        isLoading={chaptersLoading}
                        isError={queryErrors.chapters != null}
                        error={queryErrors.chapters?.error}
                        onRetry={queryErrors.chapters?.refetch}
                    />
                )}
                {/* Draggable right-edge resize handle for desktop Stories rail */}
                <div
                    role="separator"
                    aria-orientation="vertical"
                    aria-label="Resize stories sidebar"
                    onMouseDown={handleStartSidebarResize}
                    className="hidden lg:block absolute top-0 right-0 w-1.5 h-full cursor-col-resize hover:bg-indigo-500/40 active:bg-indigo-400/60 transition-colors z-30"
                />
            </div>

            <div className="flex-1 flex flex-col min-w-0 relative">
                {!activeStoryId ? (
                    <>
                        <div className="flex-1 flex items-center justify-center">
                            <EmptyState
                                title="No Story Selected"
                                description="Select a story from the sidebar or enter a living world in Story mode."
                                primaryLabel="Enter World (Story)"
                                primaryAction={() => setShowCreateModal(true)}
                                secondaryLabel="Browse Worlds"
                                secondaryAction={() => navigate('/worlds')}
                            />
                        </div>
                    </>
                ) : (
                    <>
                        <div className="flex-1 flex min-h-0 relative">
                            <div className={clsx(
                                "flex-1 flex flex-col min-w-0",
                                mobileTab === 'write' ? "flex" : "hidden lg:flex"
                            )}>
                                <StoryHeader
                                    activeStory={activeStory}
                                    activeChapter={activeChapter}
                                    activeChapterId={activeChapterId}
                                    worlds={worlds}
                                    isGeneratingTitle={isGeneratingTitle}
                                    onAutoGenerateTitle={handleAutoGenerateTitle}
                                    isSaving={updateChapter.isPending}
                                    saveStatus={saveStatus}
                                    onSave={handleSaveChapter}
                                    isStreaming={isStreaming}
                                    isPanelOpen={isPanelOpen}
                                    onTogglePanel={() => setIsPanelOpen((v) => !v)}
                                    storiesCollapsed={storiesCollapsed}
                                    onToggleStories={() => setStoriesCollapsed((v) => !v)}
                                    focusMode={focusMode}
                                    onToggleFocusMode={handleToggleFocusMode}
                                    readingWidth={readingWidth}
                                    onReadingWidthChange={setReadingWidth}
                                    fontSize={fontSize}
                                    onFontSizeChange={setFontSize}
                                    fontFamily={fontFamily}
                                    onFontFamilyChange={setFontFamily}
                                    onResetLayout={handleResetLayout}
                                    onSummarizeChapter={() => handleOpenStoryAction('summarize')}
                                    mobileTab={mobileTab}
                                    onOpenContextMobile={() => { setIsPanelOpen((v) => !v); setMobileTab('context'); }}
                                    onTitleChange={handleStoryTitleUpdate}
                                    onExport={handleExportStory}
                                    onStartChat={handleStartChat}
                                    isStartingChat={startChat.isPending}
                                    onUpgradeToChronicle={handleUpgradeToChronicle}
                                    isUpgradingChronicle={isUpgradingChronicle}
                                    onOpenOriginChat={(chatId) => navigate(`/chat/${chatId}`)}
                                    onScanWorldbuilding={handleScanWorldbuilding}
                                    isDiscoveringWorld={discoverWorldbuilding.isPending}
                                    onNarrate={handleNarrateChapter}
                                    onPublish={handlePublishStory}
                                    isPublished={activeStory?.is_published}
                                    onOpenRevisions={activeChapterId ? () => setRevisionsOpen(true) : undefined}
                                />
                                {activeStory && (
                                    <div
                                        data-testid="legacy-story-banner"
                                        className="shrink-0 flex flex-wrap items-center justify-between gap-2 px-4 py-2 border-b border-[color-mix(in_oklch,var(--atelier-warning)_25%,var(--atelier-border))] bg-[color-mix(in_oklch,var(--atelier-surface)_90%,var(--atelier-warning)_5%)] text-xs"
                                    >
                                        <span className="text-[var(--atelier-text-secondary)]">
                                            <strong className="font-semibold text-[var(--atelier-warning)]">Legacy Story</strong>
                                            {' '}— New sessions use the Unified Chronicle (dialogue, prose, cutaways &amp; Book View together).
                                        </span>
                                        <button
                                            type="button"
                                            disabled={isUpgradingChronicle}
                                            onClick={handleUpgradeToChronicle}
                                            className="no-touch-padding inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[var(--atelier-accent-solid)] text-[var(--atelier-accent-text)] text-2xs font-semibold hover:brightness-110 disabled:opacity-50 transition-all cursor-pointer shrink-0"
                                        >
                                            <Sparkles size={11} aria-hidden="true" />
                                            {isUpgradingChronicle ? 'Upgrading…' : 'Upgrade copy to Chronicle'}
                                        </button>
                                    </div>
                                )}
                                <StoryEditor
                                    isSourceMode={isSourceMode}
                                    onToggleSourceMode={() => setIsSourceMode((v) => !v)}
                                    editorContent={editorContent}
                                    onEditorChange={(v) => { isDirtyRef.current = true; setSaveStatus('dirty'); setEditorContent(v); }}
                                    textareaRef={textareaRef}
                                    editorHandleRef={editorHandleRef}
                                    isStreaming={isStreaming}
                                    activeChapterId={activeChapterId}
                                    wordCount={wordCount}
                                    readingTimeMinutes={readingTimeMinutes}
                                    wordCountGoal={activeStory?.word_count_goal || null}
                                    onAiAction={handleOpenStoryAction}
                                    characters={characters}
                                    lorebooks={lorebooks}
                                    readingWidth={readingWidth}
                                    fontSize={fontSize}
                                    fontFamily={fontFamily}
                                    headerSlot={(() => {
                                        const linkedWorld = worlds.find((w) => w.id === activeStory?.world_id);
                                        return (
                                            <StoryChapterArtBanner
                                                storyImages={storyImages}
                                                worldCoverPath={linkedWorld?.resolved_cover_image_path || linkedWorld?.cover_image_path || null}
                                                worldName={linkedWorld?.name || activeStory?.title || ''}
                                                chapterTitle={activeChapter?.title || (activeChapter ? `Chapter ${activeChapter.chapter_number}` : '')}
                                                isIllustrating={isIllustrating}
                                                onIllustrate={handleIllustrate}
                                                onOpenGallery={() => setShowGallery(true)}
                                                collapsed={artCollapsed}
                                                onToggleCollapsed={() => setArtCollapsed((v) => !v)}
                                            />
                                        );
                                    })()}
                                />
                                {activeChapterId && (
                                    <StoryDirectorDeck
                                        activeStory={activeStory}
                                        activeChapter={activeChapter}
                                        editorContent={editorContent}
                                        onSelectChoice={handleDirectorChoice}
                                        isStreaming={isStreaming}
                                        isOpen={showDirectorDeck}
                                        onClose={() => setShowDirectorDeck(false)}
                                    />
                                )}
                                {activeChapterId && (
                                    <div className="relative z-10 px-2.5 sm:px-4 lg:px-6 pb-3 pt-2 border-t border-white/5 bg-gray-900/50 backdrop-blur-md shrink-0">
                                        {showBeatsPanel && (
                                            <StoryBeatsPanel
                                                beats={activeChapter?.beats || []}
                                                isStreaming={isStreaming}
                                                branchingBeatId={branchingBeatId}
                                                branchPending={branchChapter.isPending}
                                                onBranch={handleBranchFromBeat}
                                                onReorder={handleReorderBeats}
                                                onUpdateBeat={handleEditBeat}
                                                onDeleteBeat={handleDeleteBeat}
                                                onSelectAlternate={handleSelectAlternate}
                                                onClose={() => setShowBeatsPanel(false)}
                                                beatsError={queryErrors.chapters?.error}
                                                onRetryBeats={queryErrors.chapters?.refetch}
                                            />
                                        )}
                                        <StoryActionBar
                                            activeStory={activeStory}
                                            onUpdateStory={(updates) => { if (activeStoryId) updateStory.mutate({ id: activeStoryId, ...updates }); }}
                                            onOpenFullSettings={() => openStoryInspectorTab('ai')}
                                            beatCount={(activeChapter?.beats || []).length}
                                            showBeatsPanel={showBeatsPanel}
                                            onToggleBeats={() => setShowBeatsPanel(!showBeatsPanel)}
                                            showDirectorDeck={showDirectorDeck}
                                            onToggleDirectorDeck={() => setShowDirectorDeck((v) => !v)}
                                            isStreaming={isStreaming}
                                            isContinuePending={continueChapter.isPending}
                                            onContinue={handleContinue}
                                            aiDirective={aiDirective}
                                            onAiDirectiveChange={setAiDirective}
                                            canRetryLast={activeChapter?.beats?.length > 0 && activeChapter.beats[activeChapter.beats.length - 1]?.role === 'narrator'}
                                            onRetryLast={handleRetryLast}
                                            onOpenRevisions={() => setRevisionsOpen(true)}
                                            isIllustrating={isIllustrating}
                                            onIllustrate={handleIllustrate}
                                            beatInput={beatInput}
                                            onBeatInputChange={setBeatInput}
                                            onAddBeat={handleAddBeat}
                                            beatRole={beatRole}
                                            onBeatRoleChange={setBeatRole}
                                            onBatchVariations={handleBatchVariations}
                                            hasIllustration={!!lastIllustrationPrompt}
                                        />
                                    </div>
                                )}
                            </div>
                        </div>
                    </>
                )}
            </div>

            <InspectorShell
                open={Boolean(activeStoryId) && (isPanelOpen || mobileTab === 'context')}
                onClose={() => { setMobileTab('write'); setIsPanelOpen(false); }}
                title="Story Inspector"
                width={inspectorWidth}
                onWidthChange={setInspectorWidth}
                tabs={[
                    { id: 'state', label: 'World', icon: Compass },
                    { id: 'cast', label: 'Cast', icon: Users },
                    { id: 'ai', label: 'AI', icon: Sparkles },
                    { id: 'timeline', label: 'Timeline', icon: GitBranch },
                ]}
                activeTab={storyInspectorTab}
                onTabChange={setStoryInspectorTab}
            >
                <StoryContextPanel
                    activeTab={storyInspectorTab}
                    activeStory={activeStory}
                    activeChapter={activeChapter}
                    characters={characters}
                    lorebooks={lorebooks}
                    locations={locations}
                    worlds={worlds}
                    scenarios={scenarios}
                    personas={personas}
                    queryErrors={queryErrors}
                    storyImages={storyImages}
                    chapters={chapters}
                    llmModels={llmModels}
                    defaultLlmConfig={defaultLlmConfig}
                    onClose={() => { setMobileTab('write'); setIsPanelOpen(false); }}
                    onShowGallery={() => setShowGallery(true)}
                    onUpdateStory={(updates) => { if (activeStoryId) updateStory.mutate({ id: activeStoryId, ...updates }); }}
                    onEditCharacter={setEditingCharacter}
                    onEditLorebook={(lb) => { setEditingLorebook(lb); setShowLorebookModal(true); }}
                    onEditLocation={(loc) => { setEditingLocation(loc); setShowLocationModal(true); }}
                    onOpenRevisions={activeChapterId ? () => setRevisionsOpen(true) : undefined}
                    onSnapshotChapter={activeChapterId ? handleSaveRevision : undefined}
                    isSnapshotting={createRevision.isPending}
                    onStartChat={handleStartChat}
                    isStartingChat={startChat.isPending}
                />
            </InspectorShell>

            <LorebookModal
                isOpen={showLorebookModal}
                onClose={() => { setEditingLorebook(null); setShowLorebookModal(false); }}
                lorebook={editingLorebook}
            />

            {/* Must live OUTSIDE the `!activeStoryId` branch: setEditingCharacter
                is only ever called from StoryContextPanel, which renders only
                when a story is active. Inside the branch "Edit Character" from
                the context panel did nothing at all. */}
            {editingCharacter && (
                <CharacterModal
                    isOpen={true}
                    onClose={() => setEditingCharacter(null)}
                    character={editingCharacter}
                    onSave={handleSaveCharacter}
                />
            )}

            <LocationModal
                isOpen={showLocationModal}
                onClose={() => { setEditingLocation(null); setShowLocationModal(false); }}
                location={editingLocation}
            />

            <IllustrateModal
                isOpen={showIllustrateModal}
                prompt={illustratePrompt}
                onPromptChange={setIllustratePrompt}
                onConfirm={handleConfirmIllustrate}
                onClose={() => { setShowIllustrateModal(false); setIllustratePrompt(''); }}
            />

            <StoryActionModal
                isOpen={!!storyAction}
                action={storyAction?.action}
                selectionText={storyAction?.selectionText || ''}
                directive={storyAction?.directive || ''}
                onDirectiveChange={(v) => setStoryAction(sa => sa ? { ...sa, directive: v } : sa)}
                isRunning={isActionRunning}
                result={actionResult}
                onConfirm={handleConfirmStoryAction}
                onApply={handleApplyStoryAction}
                onClose={handleCloseStoryAction}
            />

            <ChapterRevisionsModal
                isOpen={revisionsOpen}
                chapterTitle={activeChapter?.title || 'Untitled chapter'}
                revisions={chapterRevisions.data || []}
                isLoading={chapterRevisions.isLoading}
                isError={chapterRevisions.isError}
                error={chapterRevisions.error}
                onRetry={chapterRevisions.refetch}
                isRestoring={restoreRevision.isPending}
                onRestore={handleRestoreRevision}
                onSnapshot={handleSaveRevision}
                onClose={() => setRevisionsOpen(false)}
            />

            <StoryGalleryModal
                isOpen={showGallery}
                storyTitle={activeStory?.title}
                images={storyImages.map(img => img.path)}
                imagesError={queryErrors.storyImages?.error}
                onRetryImages={queryErrors.storyImages?.refetch}
                collectionsList={collectionsList}
                collectionsError={queryErrors.collections?.error}
                onRetryCollections={queryErrors.collections?.refetch}
                onSaveToCollection={handleSaveImageToCollection}
                onClose={() => setShowGallery(false)}
            />

            <WorldDiscoveryDrawer
                isOpen={discoveryDrawerOpen}
                onClose={() => setDiscoveryDrawerOpen(false)}
                discoveries={discoveredEntities}
                storyId={activeStoryId}
                worldId={activeStory?.world_id}
                chapterTitle={activeChapter?.title}
            />

            {/* Shared mobile bottom tab bar for the StorySandbox workspaces. */}
            </div>

            <ExportModal
                story={activeStory}
                storyId={activeStoryId}
                chapterId={activeChapterId}
                isOpen={isExportModalOpen}
                onClose={() => setIsExportModalOpen(false)}
            />

            <BottomTabBar
                inline
                tabs={[
                    { id: 'stories', label: 'Stories', icon: BookOpen },
                    { id: 'write', label: 'Write', icon: Edit3 },
                    { id: 'context', label: 'Context', icon: Layers },
                ]}
                value={mobileTab}
                onChange={setMobileTab}
                label="Story sandbox navigation"
            />

            {/* Single-layer CSS pulse for the streaming indicator (replaces
                Tailwind's per-frame animate-pulse, §1.1). One animated layer,
                not N nested pulsing divs. */}
            <style>{`
@keyframes tnh-stream-pulse { 0%,100% { opacity: .45; } 50% { opacity: 1; } }
.story-stream-pulse { animation: tnh-stream-pulse 1.5s ease-in-out infinite; }
`}</style>
        {/* Rendered outside the activeStoryId ternary, not inside the empty-state
            branch. The sidebar's "Import & Parse Story" button is rendered
            unconditionally and always dispatches open-parse-story, but the only
            copy of this modal used to live in the `!activeStoryId` branch — and a
            story is auto-selected as soon as one exists, so the button set
            showParseModal(true) with nothing mounted to react to it. Import was
            reachable only from the state where you have no use for it. */}
        <ParseStoryModal
            isOpen={showParseModal}
            onClose={() => setShowParseModal(false)}
            onComplete={handleParseStoryComplete}
        />
        {showCreateModal && (
            <EnterWorldModal
                isOpen={showCreateModal}
                initialWorldId={newStoryWorldId || null}
                initialMode="story"
                onClose={() => { setShowCreateModal(false); setNewStoryTitle(''); setNewStoryWorldId(''); pendingImportTextRef.current = ''; }}
                onLaunched={(res) => {
                    if (res?.mode === 'chat' && res.chat_id) {
                        navigate(`/chat/${res.chat_id}`);
                    } else if (res?.story_id) {
                        navigate(`/story/${res.story_id}`);
                    }
                }}
            />
        )}
        </PlayShell>
    );
}
