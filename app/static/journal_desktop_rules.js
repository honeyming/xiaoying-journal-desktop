(function(root){
  "use strict";

  function formatDuration(milliseconds){
    const seconds=Math.max(0,Math.round((Number(milliseconds)||0)/1000));
    const remainder=seconds%60;
    return `${Math.floor(seconds/60)}:${remainder<10?"0":""}${remainder}`;
  }

  function formatFileSize(bytes){
    const value=Number(bytes)||0;
    if(value<1024)return `${value} B`;
    if(value<1024*1024)return `${(value/1024).toFixed(1)} KB`;
    return `${(value/1024/1024).toFixed(1)} MB`;
  }

  function mimeFor(file){
    return String(file?.mime_type||file?.type||"");
  }

  function isAudio(file){
    return mimeFor(file).startsWith("audio/");
  }

  function isVideo(file){
    return mimeFor(file).startsWith("video/");
  }

  function isImage(file){
    return mimeFor(file).startsWith("image/");
  }

  function capabilityNumber(value,fallback){
    const number=Number(value);
    return Number.isFinite(number)&&number>0?number:fallback;
  }

  function effectiveCapabilities(serverCapabilities,fallback){
    const limits=serverCapabilities&&typeof serverCapabilities==="object"
      ?serverCapabilities
      :fallback;
    const multipartFile=capabilityNumber(
      limits.multipart_max_attachment_bytes,
      fallback.multipart_max_attachment_bytes
    );
    const multipartAggregate=capabilityNumber(
      limits.multipart_max_aggregate_bytes,
      fallback.multipart_max_aggregate_bytes
    );
    return {
      maxAttachments:capabilityNumber(
        limits.max_attachments,
        fallback.max_attachments
      ),
      maxImage:Math.min(
        capabilityNumber(
          limits.max_image_bytes,
          fallback.max_image_bytes
        ),
        multipartFile
      ),
      maxFile:Math.min(
        capabilityNumber(
          limits.max_file_bytes,
          fallback.max_file_bytes
        ),
        multipartFile
      ),
      maxVideo:Math.min(
        capabilityNumber(
          limits.max_video_bytes,
          fallback.max_video_bytes
        ),
        multipartFile
      ),
      maxAggregate:Math.min(
        capabilityNumber(
          limits.max_aggregate_bytes,
          fallback.max_aggregate_bytes
        ),
        multipartAggregate
      )
    };
  }

  function validateDraftFiles(files,limits,phoneRouteEnabled){
    if(phoneRouteEnabled)return "";
    if(files.length>limits.maxAttachments){
      return `最多选择 ${limits.maxAttachments} 个附件`;
    }
    let total=0;
    for(const file of files){
      const size=Number(file.size)||0;
      total+=size;
      const mime=mimeFor(file);
      const limit=mime.startsWith("image/")
        ?limits.maxImage
        :mime.startsWith("video/")
          ?limits.maxVideo
          :limits.maxFile;
      if(size>limit){
        return `${file.name||"附件"} 超过 ${formatFileSize(limit)} 上限`;
      }
    }
    if(total>limits.maxAggregate){
      return `本次附件合计超过 ${formatFileSize(limits.maxAggregate)} 上限`;
    }
    return "";
  }

  function normalizeThemePreference(value){
    return ["system","light","dark"].includes(value)?value:"system";
  }

  function resolveTheme(preference,systemDark){
    const clean=normalizeThemePreference(preference);
    if(clean==="dark")return "dark";
    if(clean==="light")return "light";
    return systemDark?"dark":"light";
  }

  function nextThemePreference(current,resolved){
    if(current==="system")return resolved==="dark"?"light":"dark";
    if(current==="dark")return "light";
    return "system";
  }

  const api={
    formatDuration,
    formatFileSize,
    isAudio,
    isVideo,
    isImage,
    effectiveCapabilities,
    validateDraftFiles,
    normalizeThemePreference,
    resolveTheme,
    nextThemePreference
  };
  root.XiaoyingDesktopRules=api;
  if(typeof module!=="undefined"&&module.exports)module.exports=api;
})(typeof window!=="undefined"?window:globalThis);
