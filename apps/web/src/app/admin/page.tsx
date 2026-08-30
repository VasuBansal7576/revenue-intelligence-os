import { RevenueRoutePage } from "../revenue-pages";
import { PipelineExport } from "./pipeline-export";

export const dynamic = "force-dynamic";

export default function AdminPage() {
  return <RevenueRoutePage after={<PipelineExport />} route="admin" />;
}
