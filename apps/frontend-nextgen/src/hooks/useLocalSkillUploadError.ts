import { BackendRequestError } from '@/services/botWorkshop';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { SkillUploadValidationError } from '@/utils/skillPackageUpload';
import { useState } from 'react';
import { isLocalSkillPackageError, localSkillUploadErrorMessage } from './localSkillUploadErrors';

export function useLocalSkillUploadError() {
  const [message, setMessage] = useState('');
  const handleError = (error: unknown) => {
    if (error instanceof DOMException && error.name === 'AbortError') return;
    if (error instanceof SkillUploadValidationError) {
      setMessage(error.message);
      return;
    }
    if (error instanceof BackendRequestError) {
      if (error.silent) return;
      if (isLocalSkillPackageError(error.data) || error.status === 413) {
        if (error.toastKey) useErrorNotifyStore.getState().cancel(error.toastKey);
        setMessage(localSkillUploadErrorMessage(error.data, error.status));
      } else if (
        error.status === 400 ||
        error.status === 401 ||
        error.status === 403 ||
        error.status === 404 ||
        error.status === 409 ||
        error.status === 422 ||
        (error.status !== undefined && error.status >= 500)
      ) {
        if (error.toastKey) useErrorNotifyStore.getState().cancel(error.toastKey);
        if (error.status === 400) {
          setMessage('上传请求无效，请确认目录或压缩包格式正确（最多 500 个文件、单文件 ≤ 10 MiB、总大小 ≤ 50 MiB）后重试。');
        } else if (error.status === 401) setMessage('登录状态已失效，请重新登录。');
        else if (error.status === 403) setMessage('当前账号没有权限上传 Skill，请联系 Bot 管理员。');
        else if (error.status === 404) setMessage('当前 Bot 不存在或无访问权限，请刷新页面后重试。');
        else if (error.status === 409) setMessage('当前无法上传 Skill，请稍后重试。');
        else if (error.status === 422) setMessage('上传文件信息不正确，请重新选择后重试。');
        else setMessage('Skill 服务暂时不可用，上传结果可能未确认，请刷新查看后重试。');
      }
    } else if (!(error instanceof Error && error.name === 'AceLoginRedirectError')) {
      setMessage('Skill 上传失败，请检查网络或目录权限后重试。');
    }
  };
  return { message, setMessage, handleError };
}
