import CaptureForm from './CaptureForm'
export default function CaptureView() {
  return (
    <>
      <div className="capture-page">
        <div className="page-heading">
          <div>
            <span className="eyebrow">留住当下</span>
            <h1>记录内容</h1>
            <p>想法、链接、截图和文件，一起留下</p>
          </div>
        </div>
        <CaptureForm />
        <p className="capture-draft-note">
          切换页面或刷新可恢复本标签页的草稿文字。刷新后需要重新选择附件。
        </p>
      </div>
    </>
  )
}
