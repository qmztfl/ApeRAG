'use client';

import { getNovelApiErrorInfo } from '@/lib/api/novel-knowledge';
import type { NovelProjectDetail } from '@/lib/api/novel-projects';
import { getNovelProject } from '@/lib/api/novel-projects';
import { useTranslations } from 'next-intl';
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react';

/**
 * Project-level state shared by every page of one novel workspace.
 *
 * Only the project itself lives here: chapter bodies, revisions and knowledge
 * candidates stay owned by the page or component that uses them.
 */
export type NovelProjectLoadStatus =
  | 'loading'
  | 'success'
  | 'error'
  | 'not_found';

type NovelProjectState = {
  /** Route project id the state belongs to, so a route switch cannot leak data. */
  projectId: string;
  project: NovelProjectDetail | null;
  status: NovelProjectLoadStatus;
  errorMessage: string;
};

export type NovelProjectContextValue = NovelProjectState & {
  /** Reload the project (used by error retries). */
  refresh: () => void;
  /** Apply a project returned by an update API, without a second request. */
  applyProject: (project: NovelProjectDetail) => void;
};

const NovelProjectContext = createContext<NovelProjectContextValue | null>(
  null,
);

const initialState = (projectId: string): NovelProjectState => ({
  projectId,
  project: null,
  status: 'loading',
  errorMessage: '',
});

export const useNovelProject = (): NovelProjectContextValue => {
  const value = useContext(NovelProjectContext);
  if (!value) {
    throw new Error(
      'useNovelProject must be used inside a NovelProjectProvider',
    );
  }
  return value;
};

export const NovelProjectProvider = ({
  projectId,
  children,
}: {
  projectId: string;
  children?: React.ReactNode;
}) => {
  const t = useTranslations('page_novel_projects');
  const errorFallback = t('detail.error.description');
  const [reloadKey, setReloadKey] = useState(0);
  const [state, setState] = useState<NovelProjectState>(() =>
    initialState(projectId),
  );

  // A different route project must never inherit the previous project, not even
  // for the frame before the effect below runs. Resetting during render closes
  // that gap; the effect then starts the request for the new project id.
  if (state.projectId !== projectId) {
    setState(initialState(projectId));
  }

  useEffect(() => {
    const controller = new AbortController();
    let active = true;

    getNovelProject(projectId, controller.signal)
      .then((project) => {
        if (!active) return;
        setState({
          projectId,
          project,
          status: 'success',
          errorMessage: '',
        });
      })
      .catch((error) => {
        if (!active || controller.signal.aborted) return;
        const info = getNovelApiErrorInfo(error, errorFallback);
        if (info.status === 404) {
          setState({
            projectId,
            project: null,
            status: 'not_found',
            errorMessage: '',
          });
          return;
        }
        setState({
          projectId,
          project: null,
          status: 'error',
          errorMessage:
            info.status === 401 ? t('detail.error.unauthorized') : info.message,
        });
      });

    return () => {
      // A response from a previous project / reload must not overwrite the
      // current one.
      active = false;
      controller.abort();
    };
  }, [projectId, reloadKey, errorFallback, t]);

  const refresh = useCallback(() => {
    setState((current) => ({
      ...current,
      project: null,
      status: 'loading',
      errorMessage: '',
    }));
    setReloadKey((key) => key + 1);
  }, []);

  const applyProject = useCallback((project: NovelProjectDetail) => {
    setState((current) =>
      current.projectId === project.id
        ? {
            projectId: current.projectId,
            project,
            status: 'success',
            errorMessage: '',
          }
        : current,
    );
  }, []);

  const value = useMemo<NovelProjectContextValue>(
    () => ({ ...state, refresh, applyProject }),
    [state, refresh, applyProject],
  );

  return (
    <NovelProjectContext.Provider value={value}>
      {children}
    </NovelProjectContext.Provider>
  );
};
