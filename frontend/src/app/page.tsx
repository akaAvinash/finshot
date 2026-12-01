import type { Metadata } from "next";
import { landingDescription, LandingPage } from "@/components/landing/landing-page";

export const metadata: Metadata = {
  description: landingDescription,
};

export default function Home() {
  return <LandingPage />;
}
