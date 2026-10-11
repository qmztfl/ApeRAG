'use client';

import { useBotContext } from '@/components/providers/bot-provider';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input'
import { Chat } from '@/api';
import {
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuButton,
  SidebarMenuItem,
} from '@/components/ui/sidebar';
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '@/components/ui/tooltip';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { toast } from 'sonner';
import _ from 'lodash';
import { MoreHorizontal, Pencil, Plus, Trash } from 'lucide-react';
import { useTranslations } from 'next-intl';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { useState } from 'react';

export const SideBarMenuChats = () => {
  const { bot, workspace, chats, chatCreate, chatDelete, chatUpdateTitle } = useBotContext();
  const pathname = usePathname();
  const sidebar_workspace = useTranslations('sidebar_workspace');

  const [renameOpen, setRenameOpen] = useState(false);
  const [renameTarget, setRenameTarget] = useState<Chat | null>(null);
  const [renameValue, setRenameValue] = useState('');
  const [renameLoading, setRenameLoading] = useState(false);

  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Chat | null>(null);
  const [deleteLoading, setDeleteLoading] = useState(false);

  const openRename = (chat: Chat) => {
    setRenameTarget(chat);
    setRenameValue(chat.title ?? '');
    setRenameOpen(true);
  };

  const submitRename = async () => {
    if (!renameTarget) return;
    const title = renameValue.trim();
    if (!title || title === renameTarget.title) {
      setRenameOpen(false);
      return;
    }
    try {
      setRenameLoading(true);
      await chatUpdateTitle?.(renameTarget, title);
      setRenameOpen(false);
      toast.success(sidebar_workspace('dialog.save_success'));
    } catch (err) {
      console.error(sidebar_workspace('dialog.rename_error'), err);
      // 这里可以加 toast 提示
      toast.error(sidebar_workspace('dialog.rename_error'));
    } finally {
      setRenameLoading(false);
    }
  };


  const openDelete = (chat: Chat) => {
    setDeleteTarget(chat);
    setDeleteOpen(true);
  };

  const submitDelete = async () => {
    if (!deleteTarget) return;
    try {
      setDeleteLoading(true);
      chatDelete?.(deleteTarget);
      setDeleteOpen(false);
      toast.success(sidebar_workspace('dialog.delete_success'));
    } catch (err) {
      console.error('删除失败', err);
      toast.error(sidebar_workspace('dialog.delete_error'));
    } finally {
      setDeleteLoading(false);
    }
  };
  return (
    <>
    <SidebarGroup>
      <SidebarGroupLabel className="mb-1 flex flex-row justify-between pr-0">
        <span>{sidebar_workspace('chats')}</span>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              className="-mr-0.5 size-8 cursor-pointer"
              onClick={chatCreate}
              size="icon"
              variant="secondary"
            >
              <Plus />
              <span className="sr-only">{sidebar_workspace('chats_new')}</span>
            </Button>
          </TooltipTrigger>
          <TooltipContent side="right">
            {sidebar_workspace('chats_new')}
          </TooltipContent>
        </Tooltip>
      </SidebarGroupLabel>

      <SidebarGroupContent>
        <SidebarMenu>
          {chats?.map((chat) => {
            let url = `/bots/${bot?.id}/chats/${chat.id}`;
            if (workspace) {
              url = '/workspace' + url;
            }
            return (
              <SidebarMenuItem key={chat.id} className="group/item">
                <SidebarMenuButton
                  asChild
                  isActive={pathname === url}
                  className="data-[active=true]:font-normal"
                >
                  <Link href={url}>
                    <div className="truncate">
                      {_.isEmpty(chat.title) || chat.title === 'New Chat'
                        ? sidebar_workspace('display_empty_title')
                        : chat.title}
                    </div>
                  </Link>
                </SidebarMenuButton>
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <SidebarMenuAction className="invisible cursor-pointer group-hover/item:visible hover:bg-transparent">
                      <MoreHorizontal className="text-muted-foreground" />
                    </SidebarMenuAction>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent side="right" align="start">
                    <DropdownMenuItem onClick={() => openRename(chat)}>
                      <Pencil />
                      <span>{sidebar_workspace('rename')}</span>
                    </DropdownMenuItem>
                    <DropdownMenuItem onClick={() => openDelete(chat)}
                      className="text-destructive focus:text-destructive">
                      <Trash className="text-destructive"/>
                      <span>{sidebar_workspace('delete')}</span>
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </SidebarMenuItem>
            );
          })}
        </SidebarMenu>
      </SidebarGroupContent>
    </SidebarGroup>
    <Dialog open={renameOpen} onOpenChange={setRenameOpen}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{sidebar_workspace('dialog.rename_title')}</DialogTitle>
        </DialogHeader>
        <Input
          value={renameValue}
          onChange={(e) => setRenameValue(e.target.value)}
          placeholder={sidebar_workspace('dialog.rename_placeholder')}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              submitRename();
            }
          }}
          autoFocus
        />
        <DialogFooter>
          <Button
            variant="outline"
            onClick={() => setRenameOpen(false)}
            disabled={renameLoading}
          >
            {sidebar_workspace('dialog.cancel')}
          </Button>
          <Button onClick={submitRename} disabled={renameLoading}>
            {renameLoading ? sidebar_workspace('dialog.saving') : sidebar_workspace('dialog.save')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    <Dialog open={deleteOpen} onOpenChange={setDeleteOpen}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{sidebar_workspace('dialog.delete_title')}</DialogTitle>
        </DialogHeader>
        <p className="text-muted-foreground text-sm">
          {sidebar_workspace('dialog.delete_confirm')}
        </p>
        <DialogFooter>
          <Button
            variant="outline"
            onClick={() => setDeleteOpen(false)}
            disabled={deleteLoading}
          >
            {sidebar_workspace('dialog.cancel')}
          </Button>
          <Button
            variant="destructive"
            onClick={submitDelete}
            disabled={deleteLoading}
          >
            {deleteLoading
              ? '...'
              : sidebar_workspace('dialog.delete')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    </>
  );
};
