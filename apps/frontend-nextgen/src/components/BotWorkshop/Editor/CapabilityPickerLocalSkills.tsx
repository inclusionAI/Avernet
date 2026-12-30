import { SkillPackageDropzone } from '@/components/SkillPackageDropzone/SkillPackageDropzone';
import type { BotEditorSkill } from '@/domain/botEditor';
import { LocalSkillsPanel } from './LocalSkillsPanel';

interface CapabilityPickerLocalSkillsProps {
  visible: boolean;
  skills: BotEditorSkill[];
  editable: boolean;
  uploading: boolean;
  zipUploading?: boolean;
  error?: string;
  onUploadFolder?: (files: File[]) => Promise<void>;
  onUploadZip?: (archive: File) => Promise<void>;
  onUploadError?: (message: string) => void;
  onLocalToggle?: (skill: BotEditorSkill) => Promise<void>;
  onLocalDelete?: (id: string) => Promise<void>;
  onLocalUpload?: (file: File) => Promise<BotEditorSkill | void>;
}

export function CapabilityPickerLocalSkills(props: CapabilityPickerLocalSkillsProps) {
  if (!props.visible) return null;
  const hasUnifiedUpload = Boolean(props.onUploadFolder || props.onUploadZip);
  return (
    <>
      {hasUnifiedUpload ? (
        <SkillPackageDropzone
          density="compact"
          busy={props.uploading}
          zipBusy={props.zipUploading}
          disabled={!props.editable}
          error={props.error || null}
          onSelectDirectoryFiles={(files) => props.onUploadFolder?.(files)}
          onSelectZipFile={props.onUploadZip ? (archive) => props.onUploadZip?.(archive) : undefined}
          onError={props.onUploadError}
        />
      ) : null}
      {props.onLocalToggle && props.onLocalDelete && props.onLocalUpload ? (
        <LocalSkillsPanel
          embedded
          skills={props.skills}
          editable={props.editable}
          onToggle={props.onLocalToggle}
          onDelete={props.onLocalDelete}
          onUpload={props.onLocalUpload}
        />
      ) : null}
    </>
  );
}
