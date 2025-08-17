"""
author: Junaid Zaheer
linkedIn: https://www.linkedin.com/in/junaid-zaheer/
upwork: https://www.upwork.com/freelancers/~01ae5a43071b982081
mail: junaidzaheer2311@gmail.com
contact: +923104278513
Cars Direct Scraper using Selenium WebDriver
This approach uses a real browser to avoid detection
"""

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, NoSuchElementException
import time
import random
import json
import csv
import os
import re
from datetime import datetime
import re

class CarsDirectScraper:
    def __init__(self, headless=True):
        self.setup_driver(headless)
        # Page 1 has no pageNum parameter; subsequent pages use &pageNum=N
        self.base_url = "https://www.carsdirect.com/used_cars/listings?distance=unlimited"
        self.page_url = self.base_url + "&pageNum={}"
        self.output_dir = "output"
        self.ensure_output_directory()
        # Fixed, normalized CSV schema and order
        self.FIELDNAMES = [
            'url', 'listing_id',
            'title', 'trim',
            'price', 'mileage', 'image_url',
            'is_first_owner', 'preferred_seller', 'certified_preowned', 'price_drop',
            'dealer_name', 'dealer_distance_mi', 'dealer_phone',
            'page', 'position'
        ]
        
    def ensure_output_directory(self):
        """Ensure the output directory exists"""
        if not os.path.exists(self.output_dir):
            os.makedirs(self.output_dir)
            print(f"📁 Created output directory: {self.output_dir}")
        else:
            print(f"📁 Using existing output directory: {self.output_dir}")
        
    def setup_driver(self, headless=True):
        """Setup Chrome WebDriver with appropriate options"""
        chrome_options = Options()
        
        if headless:
            chrome_options.add_argument("--headless")
        
        # Add options to avoid detection
        chrome_options.add_argument("--no-sandbox")
        chrome_options.add_argument("--disable-dev-shm-usage")
        chrome_options.add_argument("--disable-blink-features=AutomationControlled")
        chrome_options.add_experimental_option("excludeSwitches", ["enable-automation"])
        chrome_options.add_experimental_option('useAutomationExtension', False)
        chrome_options.add_argument("--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36")
        
        try:
            # Try to create driver (you might need to specify the path to chromedriver)
            self.driver = webdriver.Chrome(options=chrome_options)
            self.driver.execute_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            print("✅ Chrome WebDriver initialized successfully")
        except Exception as e:
            print(f"❌ Failed to initialize WebDriver: {e}")
            print("💡 Please install ChromeDriver and ensure it's in your PATH")
            print("💡 Or download from: https://chromedriver.chromium.org/")
            raise
    
    def get_listing_links(self, page_num):
        """Scrape a single page for car listing links"""
        url = self.base_url if page_num == 1 else self.page_url.format(page_num)
        links = []
        
        try:
            print(f"🔎 Loading page {page_num} -> {url}")
            self.driver.get(url)
            
            # Wait for the listings container to load
            wait = WebDriverWait(self.driver, 15)
            listings_container = wait.until(
                EC.presence_of_element_located((By.CLASS_NAME, "usedCarListingBlockSet"))
            )
            
            # Find all rows first to preserve on-screen order
            rows = wait.until(
                EC.presence_of_all_elements_located((By.CSS_SELECTOR, ".usedCarListingBlockSet .listingRow"))
            )
            print(f"📊 Found {len(rows)} listing rows on page {page_num}")

            position = 1  # sequential position mirroring visual order
            for row in rows:
                # Within each row, get the two blocks and sort by data-listingindex (0, then 1)
                row_blocks = row.find_elements(By.CSS_SELECTOR, ".listingBlock")
                row_blocks_sorted = sorted(
                    row_blocks,
                    key=lambda el: int(el.get_attribute("data-listingindex") or 0)
                )

                for block in row_blocks_sorted:
                    try:
                        # Find the anchor tag within each listing block
                        a_tag = block.find_element(By.TAG_NAME, "a")
                        href = a_tag.get_attribute("href")
                        listing_id = a_tag.get_attribute("data-listingid")
                        
                        # Extract car title and trim
                        try:
                            title_element = block.find_element(By.CLASS_NAME, "ymmListRowTitle")
                            title = title_element.text.strip()
                        except NoSuchElementException:
                            title = "Unknown"
                        try:
                            trim_element = block.find_element(By.CLASS_NAME, "ymmListRowTrim")
                            trim = trim_element.text.strip()
                        except NoSuchElementException:
                            trim = ""
                        
                        # Extract price
                        try:
                            price_element = block.find_element(By.CLASS_NAME, "priceLine")
                            price = price_element.text.strip()
                        except NoSuchElementException:
                            price = "Unknown"
                        
                        # Extract mileage
                        try:
                            mile_element = block.find_element(By.CLASS_NAME, "mileLine")
                            mileage = mile_element.text.strip()
                        except NoSuchElementException:
                            mileage = "Unknown"
                        
                        # Extract dealer info (contactBlock), parse into normalized fields
                        try:
                            contact_element = block.find_element(By.CLASS_NAME, "contactBlock")
                            dealer_info = contact_element.text.strip()
                            dealer_name = ""
                            dealer_distance_mi = None
                            dealer_phone = ""
                            spans = contact_element.find_elements(By.TAG_NAME, "span")
                            if spans:
                                # phone is typically the last span
                                dealer_phone = (spans[-1].text or "").strip()
                                # first span has name and nested distance (e.g., (10mi))
                                first_text = (spans[0].text or "").strip()
                                m = re.search(r"\((\d+)mi\)", first_text)
                                if m:
                                    try:
                                        dealer_distance_mi = int(m.group(1))
                                    except ValueError:
                                        dealer_distance_mi = None
                                    dealer_name = first_text.replace(m.group(0), "").strip()
                                else:
                                    dealer_name = first_text
                        except NoSuchElementException:
                            dealer_info = ""
                            dealer_name = ""
                            dealer_distance_mi = None
                            dealer_phone = ""

                        # Owner info (1 Owner?) from carfaxBlock
                        is_first_owner = False
                        owner_text = ""
                        try:
                            owner_span = block.find_element(By.CSS_SELECTOR, ".carfaxBlock span")
                            owner_text = owner_span.text.strip()
                            if re.search(r"\b1\s*Owner\b", owner_text, re.IGNORECASE):
                                is_first_owner = True
                        except NoSuchElementException:
                            pass

                        # Thumbnail image URL
                        image_url = ""
                        try:
                            img = block.find_element(By.CSS_SELECTOR, ".thumbCell img.listingThumb")
                            src = img.get_attribute("src") or ""
                            if src.startswith("//"):
                                src = "https:" + src
                            image_url = src
                        except NoSuchElementException:
                            pass

                        # Special tags block checks
                        preferred_seller = len(block.find_elements(By.CSS_SELECTOR, ".specialTagsBlock .preferredCell")) > 0
                        certified_preowned = len(block.find_elements(By.CSS_SELECTOR, ".specialTagsBlock .certifiedCell")) > 0
                        price_drop = len(block.find_elements(By.CSS_SELECTOR, ".specialTagsBlock .priceCutCell")) > 0
                        
                        if href:
                            link_data = {
                                'url': href,
                                'listing_id': listing_id or '',
                                # Raw class-style fields requested
                                # 'ymmListRowTitle': title,
                                # 'ymmListRowTrim': trim,
                                # 'priceLine': price,
                                # 'mileLine': mileage,
                                # Normalized/extra
                                'title': title,
                                'trim': trim,
                                'price': price,
                                'mileage': mileage,
                                'image_url': image_url,
                                'is_first_owner': is_first_owner,
                                'preferred_seller': preferred_seller,
                                'certified_preowned': certified_preowned,
                                'price_drop': price_drop,
                                'dealer_name': dealer_name,
                                'dealer_distance_mi': dealer_distance_mi,
                                'dealer_phone': dealer_phone,
                                
                                'page': page_num,
                                'position': position
                            }
                            links.append(link_data)
                            position += 1
                    
                    except NoSuchElementException:
                        continue
                    except Exception as e:
                        print(f"⚠️ Error processing listing block: {e}")
                        continue
            
            # Random delay to avoid being flagged
            time.sleep(random.uniform(2, 4))
            return links
            
        except TimeoutException:
            print(f"⏰ Timeout waiting for page {page_num} to load")
            return []
        except Exception as e:
            print(f"❌ Error scraping page {page_num}: {e}")
            return []
    
    def scrape_multiple_pages(self, start_page=1, end_page=5, save_to_file=True):
        """Scrape multiple pages"""
        all_links = []
        failed_pages = []
        
        for page in range(start_page, end_page + 1):
            links = self.get_listing_links(page)
            
            if links:
                print(f"✅ Found {len(links)} listings on page {page}")
                all_links.extend(links)
            else:
                failed_pages.append(page)
                print(f"❌ No listings found on page {page}")
            
            # Progressive delay
            delay = random.uniform(3, 6) if failed_pages else random.uniform(2, 4)
            time.sleep(delay)
        
        print(f"\n📈 Scraping Summary:")
        print(f"Total pages attempted: {end_page - start_page + 1}")
        print(f"Total listings collected: {len(all_links)}")
        print(f"Failed pages: {len(failed_pages)} - {failed_pages}")
        
        if save_to_file and all_links:
            # Append to a single CSV file under output folder
            self.save_results_to_file(all_links, filename="cars_direct_listings.csv", append=True)
        
        return all_links
    
    def save_results_to_file(self, links, filename: str | None = None, append: bool = True):
        """Save scraping results to a CSV in the output directory (appending by default)."""
        if not links:
            return None
        csv_filename = os.path.join(self.output_dir, filename or "cars_direct_listings.csv")
        file_exists = os.path.exists(csv_filename)
        
        # If appending to an existing file, verify header matches; otherwise redirect to normalized file
        target_filename = csv_filename
        if append and file_exists:
            try:
                with open(csv_filename, 'r', newline='', encoding='utf-8') as rf:
                    reader = csv.reader(rf)
                    header = next(reader, [])
                if header != self.FIELDNAMES:
                    # Switch to normalized output file
                    target_filename = os.path.join(self.output_dir, "cars_direct_listings_normalized.csv")
                    if not os.path.exists(target_filename):
                        with open(target_filename, 'w', newline='', encoding='utf-8') as wf:
                            writer = csv.DictWriter(wf, fieldnames=self.FIELDNAMES, extrasaction='ignore')
                            writer.writeheader()
                    print(f"↪️  Existing CSV header mismatch detected. Writing to normalized file: {target_filename}")
            except Exception as e:
                print(f"⚠️  Could not verify existing CSV header ({e}). Proceeding with default filename.")

        mode = 'a' if append else 'w'
        with open(target_filename, mode, newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=self.FIELDNAMES, extrasaction='ignore')
            if (target_filename == csv_filename and (not file_exists or not append)) or (target_filename != csv_filename and mode == 'w'):
                writer.writeheader()
            writer.writerows(links)
        print(f"💾 Appended {len(links)} listings to {target_filename}")
        return target_filename
    
    
    def test_single_page(self):
        """Test scraping on a single page"""
        print("🧪 Testing single page scraping...")
        links = self.get_listing_links(1)
        if links:
            print(f"✅ Test successful! Found {len(links)} listings")
            for i, link in enumerate(links[:3], 1):
                print(f"  {i}. {link['title']} - ${link['price']} - {link['url']}")
        else:
            print("❌ Test failed - no listings found")
        return links
    
    def close(self):
        """Close the browser"""
        if hasattr(self, 'driver'):
            self.driver.quit()
            print("🔒 Browser closed")

def main():
    scraper = None
    try:
        print("🚀 Cars Direct Selenium Scraper Starting...")
        print("⚠️  Make sure you have ChromeDriver installed!")
        
        # Create scraper instance
        scraper = CarsDirectScraper(headless=False)  # Set to True for headless mode
        
        # Non-interactive: scrape only the base URL (page 1) for verification
        print("\n➡️  Scraping base URL (page 1) only...")
        all_links = scraper.scrape_multiple_pages(start_page=1, end_page=1, save_to_file=True)
        
        # Show a quick sample
        if all_links:
            print("\n📋 Sample results from page 1:")
            for i, link in enumerate(all_links[:10], 1):
                print(f"  {i}. {link['title']} - {link['price']} - {link['url']}")
        print(f"\n📁 Appended results to: {os.path.join(scraper.output_dir, 'cars_direct_listings.csv')}")
            
    except Exception as e:
        print(f"❌ Critical error: {e}")
    finally:
        if scraper:
            scraper.close()

if __name__ == "__main__":
    main()
